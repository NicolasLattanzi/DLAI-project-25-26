import csv
import json
from pathlib import Path

import numpy as np
import pytest
import torch
from PIL import Image

from model.demo import ALTEZZA_TITOLO, SCALA, disegna, esegui
from model.model import M1
from model.render import Libreria, ridisegna
from model.train import addestra, carica_config, controllo_batch, fattore_lr, ottimizzatore

FEAT_X1 = Path("data/dataset/features_dinov3_s16.npy")
FEAT_X2 = Path("data/dataset/features_dinov3_s16_x2.npy")
SKIP_NO_X1 = pytest.mark.skipif(not FEAT_X1.exists(), reason=f"Missing {FEAT_X1}")
SKIP_NO_X2 = pytest.mark.skipif(not FEAT_X2.exists(), reason=f"Missing {FEAT_X2}")

ALL_CONFIGS = [
    "configs/model_conf.yaml",
    "configs/model_conf_segnata.yaml",
    "configs/model_conf_x2.yaml",
    "configs/model_conf_x2_pixel.yaml",
    "configs/model_conf_x2_pixel_dino.yaml",
]


# --- Training & Configs ---

def test_lr_schedule():
    assert fattore_lr(0, 1000, 18000) == 0.0
    assert fattore_lr(1000, 1000, 18000) == 1.0
    assert abs(fattore_lr(9500, 1000, 18000) - 0.5) < 1e-9
    assert fattore_lr(18000, 1000, 18000) < 1e-9


def test_optimizer_no_decay():
    m = M1()
    decay, no_decay = ottimizzatore(m, 3e-4, 0.05).param_groups
    assert decay["weight_decay"] == 0.05
    assert no_decay["weight_decay"] == 0.0
    no_decay_ids = {id(p) for p in no_decay["params"]}
    for mod in m.modules():
        if isinstance(mod, (torch.nn.LayerNorm, torch.nn.Embedding)):
            assert all(id(p) in no_decay_ids for p in mod.parameters())


@pytest.mark.parametrize("cfg_path", ALL_CONFIGS)
def test_config_thresholds(cfg_path):
    cfg = carica_config(cfg_path)
    w = cfg["addestramento"]["pos_weight"]
    assert max(cfg["soglie"]) >= w / (w + 1)


@pytest.mark.parametrize(
    "base_path, derived_path, base_name, derived_name, diffs",
    [
        (
            "configs/model_conf.yaml",
            "configs/model_conf_x2.yaml",
            "m1",
            "m1_x2",
            [(None, "scala", 2), ("modello", "d_celle", 1536)],
        ),
        (
            "configs/model_conf_x2.yaml",
            "configs/model_conf_x2_pixel.yaml",
            "m1_x2",
            "m1_x2_pixel",
            [("modello", "pixel", 256), ("modello", "pixel_drop", 0.2)],
        ),
        (
            "configs/model_conf_x2_pixel.yaml",
            "configs/model_conf_x2_pixel_dino.yaml",
            "m1_x2_pixel",
            "m1_x2_pixel_dino",
            [("modello", "dino", 2), ("addestramento", "lr_dino", 2e-5)],
        ),
    ],
)
def test_config_diffs(base_path, derived_path, base_name, derived_name, diffs):
    base, derived = carica_config(base_path), carica_config(derived_path)
    assert base.pop("nome") == base_name
    assert derived.pop("nome") == derived_name
    for section, key, expected in diffs:
        target = derived if section is None else derived[section]
        assert target.pop(key) == expected
    assert derived == base


@SKIP_NO_X1
def test_train_reproducible(tmp_path, small_cfg):
    run_a = addestra(small_cfg(tmp_path / "a"), "cpu", limite_train=64, limite_val=32)
    run_b = addestra(small_cfg(tmp_path / "b"), "cpu", limite_train=64, limite_val=32)
    for fname in ("config.yaml", "metrics.csv", "best.pt", "summary.json"):
        assert (run_a / fname).exists()
    assert len(list((run_a / "examples").glob("*.png"))) == 2

    def read_metrics(run_dir):
        with open(run_dir / "metrics.csv", encoding="utf-8") as f:
            return [{k: v for k, v in r.items() if k != "minutes"} for r in csv.DictReader(f)]

    rows_a = read_metrics(run_a)
    assert len(rows_a) == 2
    assert rows_a == read_metrics(run_b)
    expected_cols = {"epoch", "train_loss", "tau", "success", "perception_cells", "unrequested_per_example"}
    assert expected_cols <= set(rows_a[0])


@SKIP_NO_X1
def test_train_group_metrics(tmp_path, small_cfg):
    run_dir = addestra(small_cfg(tmp_path), "cpu", limite_train=64, limite_val=32, esempi=0)
    with open(run_dir / "groups.jsonl", encoding="utf-8") as f:
        rows = [json.loads(line) for line in f]
    assert [r["epoch"] for r in rows] == [1, 2]
    assert set(rows[0]) == {"epoch", "tau", "biome", "origin"}
    assert rows[0]["origin"]


@SKIP_NO_X1
def test_train_test_flag(tmp_path, small_cfg):
    no_test = addestra(small_cfg(tmp_path / "a"), "cpu", limite_train=32, limite_val=16, esempi=0)
    assert not (no_test / "test_metrics.json").exists()

    with_test = addestra(small_cfg(tmp_path / "b"), "cpu", limite_train=32, limite_val=16, esempi=0, test=True, limite_test=8)
    metrics = json.loads((with_test / "test_metrics.json").read_text(encoding="utf-8"))
    assert set(metrics) == {"test_main", "test_compositional", "test_length", "test_ambiguous"}
    assert all(0 <= v["success"] <= 1 and v["examples"] == 8 for v in metrics.values())


@SKIP_NO_X1
def test_train_scale_mismatch(tmp_path, small_cfg):
    cfg = small_cfg(tmp_path)
    cfg["modello"]["d_celle"] = 1536
    with pytest.raises(ValueError):
        addestra(cfg, "cpu", limite_train=8, limite_val=8, esempi=0)


@SKIP_NO_X2
@pytest.mark.parametrize(
    "cfg_path, expected_in_dim, has_pixel",
    [
        ("configs/model_conf_x2.yaml", 1536, False),
        ("configs/model_conf_x2_pixel.yaml", 1536 + 256, True),
    ],
)
def test_train_x2_variants(tmp_path, small_cfg, cfg_path, expected_in_dim, has_pixel):
    cfg = small_cfg(tmp_path, path=cfg_path, epochs=1)
    run_dir = addestra(cfg, "cpu", limite_train=32, limite_val=16, esempi=1)
    ck = torch.load(run_dir / "best.pt", weights_only=False)
    assert ck["state"]["celle_proj.weight"].shape == (384, expected_in_dim)
    assert ck["conf"]["scala"] == 2
    assert any(k.startswith("pixel_enc.") for k in ck["state"]) is has_pixel
    assert len(list((run_dir / "examples").glob("*.png"))) == 1


@SKIP_NO_X1
def test_overfit_single_batch(tmp_path, small_cfg):
    res = controllo_batch(small_cfg(tmp_path), "cpu", esempi=8, passi=60)
    assert 6 < res["loss_iniziale"] < 10
    assert res["loss_finale"] < res["loss_iniziale"] / 2


# --- Demo ---

def test_demo_inference():
    torch.manual_seed(0)
    m = M1().eval()
    after, seen, prob = esegui(m, 0.5, torch.randn(80, 384), torch.randn(9, 768))
    assert after.shape == (80,)
    assert seen.shape == (80,)
    assert prob.shape == (80,)
    assert ((prob >= 0) & (prob <= 1)).all()


def test_demo_draw_panels(tmp_path):
    black = np.zeros((128, 160, 3), dtype=np.uint8)
    out_file = tmp_path / "demo.png"
    disegna([("prima", black, []), ("dopo", black, [(16, (255, 40, 40))])], out_file)
    img = np.array(Image.open(out_file).convert("RGB"))
    width = 160 * SCALA
    assert img.shape == (128 * SCALA + ALTEZZA_TITOLO, 2 * width + 12, 3)
    body = img[ALTEZZA_TITOLO:]
    assert body[:, :width].max() == 0
    assert body[:, -width:].max() > 0


# --- Rendering ---

def _tile(img, c):
    return img[c // 10 * 16 : (c // 10 + 1) * 16, c % 10 * 16 : (c % 10 + 1) * 16]


def _fake_room():
    img = np.zeros((128, 160, 3), dtype=np.uint8)
    for c in range(80):
        img[c // 10 * 16 : (c // 10 + 1) * 16, c % 10 * 16 : (c % 10 + 1) * 16] = c
    return img


def test_render_preserves_unchanged():
    img = _fake_room()
    before = [".F"] * 80
    before[5] = "BV"
    after = list(before)
    after[7] = "BV"
    empty_lib = Libreria(np.zeros((0, 128, 160, 3), np.uint8), [])
    out = ridisegna(img, before, after, "nessuno", empty_lib)
    for c in range(80):
        if c != 7:
            assert np.array_equal(_tile(out, c), _tile(img, c))


def test_render_copies_nearest_tile():
    img = _fake_room()
    before = [".F"] * 80
    before[5] = before[60] = "BV"
    after = list(before)
    after[7] = "BV"
    empty_lib = Libreria(np.zeros((0, 128, 160, 3), np.uint8), [])
    out = ridisegna(img, before, after, "nessuno", empty_lib)
    assert np.array_equal(_tile(out, 7), _tile(img, 5))


def test_render_library_fallback():
    img = _fake_room()
    other = np.full((1, 128, 160, 3), 200, dtype=np.uint8)
    other[0, 16:32, 32:48] = 77
    types = [[".F"] * 10 for _ in range(8)]
    types[1][2] = "KK"
    lib = Libreria(other, [{"split": "train", "gfx_group": "G", "types": types}])
    before = [".F"] * 80
    after = list(before)
    after[40] = "KK"
    out = ridisegna(img, before, after, "G", lib)
    assert (_tile(out, 40) == 77).all()
