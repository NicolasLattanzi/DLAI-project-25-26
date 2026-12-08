import math

import numpy as np
import torch
import torch.nn.functional as F

from flan_t5.text_features import carica as load_text_features
from leveledit.evaluate import is_correct
from model.data import TIPI, carica_split, celle_pixel, per_cella, prepara_batch, solo_segnata
from model.evaluate import griglia, misure, scegli_tau
from model.loss import loss_m1


# --- Helpers ---

def _zero_outputs(batch=1):
    return (
        torch.zeros(batch, 80, 29),
        torch.full((batch, 80), -20.0),
        torch.zeros(batch, 80, 29),
    )


def _empty_solutions(batch=1):
    return (
        torch.full((batch, 80, 80), -1, dtype=torch.int8),
        torch.zeros(batch, 80, dtype=torch.bool),
    )


def _codes_to_idx(grids):
    return torch.tensor([[TIPI.index(c) for c in g] for g in grids])


# --- Data ---

def test_celle_pixel_order():
    img = torch.from_numpy(np.random.default_rng(0).integers(0, 256, (2, 128, 160, 3), dtype=np.uint8))
    out = celle_pixel(img)
    assert out.shape == (2, 80, 3, 16, 16)
    assert out.dtype == torch.uint8
    for b in range(2):
        for y, x in ((0, 0), (3, 7), (7, 9)):
            expected = img[b, 16 * y : 16 * y + 16, 16 * x : 16 * x + 16].permute(2, 0, 1)
            assert torch.equal(out[b, y * 10 + x], expected)


def test_batch_pixels(risorse):
    split = carica_split("val", risorse, limite=4)
    batch = prepara_batch(risorse, split, torch.arange(4))
    images = np.load("data/dataset/images.npz")["images"]
    assert batch["pixel"].shape == (4, 80, 3, 16, 16)
    assert batch["pixel"].dtype == torch.uint8
    for i, rec in enumerate(split.record):
        k = risorse.pos_stanza[rec["base_id"]]
        expected = celle_pixel(torch.from_numpy(images[k : k + 1]))[0]
        assert torch.equal(batch["pixel"][i], expected)


def test_per_cella_x2():
    raw = np.zeros((1, 320, 2), dtype=np.float16)
    for r in range(16):
        for c in range(20):
            raw[0, r * 20 + c] = (r, c)
    out = per_cella(raw, 2)
    assert out.shape == (1, 80, 8)
    for y in range(8):
        for x in range(10):
            expected = [2 * y, 2 * x, 2 * y, 2 * x + 1, 2 * y + 1, 2 * x, 2 * y + 1, 2 * x + 1]
            assert out[0, y * 10 + x].tolist() == expected


def test_per_cella_x1_identity():
    arr = np.random.default_rng(0).standard_normal((3, 80, 5)).astype(np.float16)
    assert np.array_equal(per_cella(arr, 1), arr)


def test_risorse_x2(risorse_x2):
    feats = np.load("data/dataset/features_dinov3_s16_x2.npy", mmap_mode="r")
    assert risorse_x2.celle.shape == (5485, 80, 1536)
    for k, y, x in ((0, 0, 0), (1234, 3, 7), (5484, 7, 9)):
        expected = np.concatenate([feats[k, (2 * y + dy) * 20 + 2 * x + dx] for dy in (0, 1) for dx in (0, 1)])
        assert np.array_equal(risorse_x2.celle[k, y * 10 + x].numpy(), expected)


def test_vocab_types():
    assert len(TIPI) == 29
    assert TIPI[0] == "_V"
    assert TIPI[22] == "BP"
    assert TIPI[28] == "MM"


def test_val_split_integrity(val_split):
    assert len(val_split.record) == 976
    assert val_split.prima.shape == (976, 80)
    assert val_split.soluzioni.shape == (976, 80, 80)
    assert val_split.soluzioni.dtype == torch.int8
    assert val_split.valide.sum(1).tolist() == [r["n_solutions"] for r in val_split.record]
    for i in (0, 500, 975):
        rec = val_split.record[i]
        assert val_split.prima[i].tolist() == [TIPI.index(c) for c in rec["before"]]
        for k, sol in enumerate(rec["solutions"]):
            assert int((val_split.soluzioni[i, k] >= 0).sum()) == len(sol["changes"])
            for y, x, code in sol["changes"]:
                assert int(val_split.soluzioni[i, k, y * 10 + x]) == TIPI.index(code)
    assert set(val_split.origine) <= {"LA", "Z1", "GEN"}
    assert len(val_split.bioma) == 976


def test_batch_features_and_text(risorse):
    split = carica_split("val", risorse, limite=8)
    batch = prepara_batch(risorse, split, torch.arange(8))
    feats = np.load("data/dataset/features_dinov3_s16.npy", mmap_mode="r")
    text_map = load_text_features()
    for i, rec in enumerate(split.record):
        expected_cells = torch.tensor(np.asarray(feats[risorse.pos_stanza[rec["base_id"]]]), dtype=torch.float32)
        assert torch.equal(batch["celle"][i], expected_cells)
        expected_text = torch.tensor(np.asarray(text_map[rec["text"]]), dtype=torch.float32)
        n = expected_text.shape[0]
        assert int((~batch["pad"][i]).sum()) == n
        assert torch.equal(batch["testo"][i, :n], expected_text)
    assert batch["celle"].shape == (8, 80, 384)
    assert batch["testo"].shape[0] == 8
    assert batch["testo"].shape[2] == 768


def test_solo_segnata(val_split):
    single = solo_segnata(val_split)
    assert single.valide.sum(1).eq(1).all()
    assert single.valide[:, 0].all()


# --- Loss ---

def test_loss_picks_closest_solution():
    p, m, n = _zero_outputs()
    s, v = _empty_solutions()
    s[0, 0, 5] = 3
    s[0, 1, 7] = 4
    v[0, :2] = True
    m[0, 7] = 20.0
    n[0, 7, 4] = 20.0
    loss, parts = loss_m1(p, m, n, torch.zeros(1, 80, dtype=torch.long), s, v, 33.2)
    assert parts["k"].tolist() == [1]
    assert abs(loss.item() - math.log(29)) < 1e-3


def test_loss_ignores_invalid_solutions():
    p, m, n = _zero_outputs()
    s, v = _empty_solutions()
    s[0, 0, 5] = 3
    v[0, 0] = True
    s[0, 1, 7] = 4
    m[0, 7] = 20.0
    n[0, 7, 4] = 20.0
    _, parts = loss_m1(p, m, n, torch.zeros(1, 80, dtype=torch.long), s, v, 33.2)
    assert parts["k"].tolist() == [0]


def test_loss_single_solution_exact():
    torch.manual_seed(0)
    p, m, n = torch.randn(2, 80, 29), torch.randn(2, 80), torch.randn(2, 80, 29)
    before = torch.randint(0, 29, (2, 80))
    s, v = _empty_solutions(2)
    s[0, 0, 3], s[0, 0, 4] = 7, 8
    s[1, 0, 60] = 21
    v[:, 0] = True
    loss, _ = loss_m1(p, m, n, before, s, v, 33.2)

    changed = (s[:, 0] >= 0).float()
    expected = 0
    for b in range(2):
        mask = changed[b].bool()
        expected += (
            F.cross_entropy(p[b], before[b])
            + F.binary_cross_entropy_with_logits(m[b], changed[b], pos_weight=torch.tensor(33.2))
            + F.cross_entropy(n[b][mask], s[b, 0][mask].long())
        )
    assert torch.allclose(loss, expected / 2, atol=1e-5)


def test_loss_pos_weight_ratio():
    p, m, n = _zero_outputs()
    s, v = _empty_solutions()
    s[0, 0, 0] = 1
    v[0, 0] = True
    before = torch.zeros(1, 80, dtype=torch.long)
    _, missed = loss_m1(p, m, n, before, s, v, 33.2)
    m_extra = m.clone()
    m_extra[0, 0] = 20.0
    m_extra[0, 1] = 20.0
    _, extra = loss_m1(p, m_extra, n, before, s, v, 33.2)
    assert abs(missed["mod"] / extra["mod"] - 33.2) < 0.05


def test_loss_bf16_stability():
    p, m, n = (x.to(torch.bfloat16) for x in _zero_outputs())
    s, v = _empty_solutions()
    s[0, 0, 5] = 3
    v[0, 0] = True
    loss, _ = loss_m1(p, m, n, torch.zeros(1, 80, dtype=torch.long), s, v, 33.2)
    assert loss.dtype == torch.float32
    assert torch.isfinite(loss)


# --- Evaluation ---

def test_grid_threshold():
    p = torch.zeros(1, 80, 29)
    p[0, :, 11] = 5
    n = torch.zeros(1, 80, 29)
    n[0, :, 21] = 5
    m = torch.full((1, 80), -10.0)
    m[0, 3] = 0.0
    assert griglia(p, m, n, 0.4)[0, 3] == 21
    assert griglia(p, m, n, 0.6)[0, 3] == 11
    assert (griglia(p, m, n, 0.4)[0, :3] == 11).all()


def test_metrics_perfect_and_noop(val_sample):
    after = _codes_to_idx([r["after"] for r in val_sample.record])
    res = misure(val_sample, after, val_sample.prima)
    assert res["successo"] == 1.0
    assert res["non_richieste_media"] == 0.0
    assert res["zero_non_richieste"] == 1.0
    assert res["perc_celle"] == 1.0
    assert misure(val_sample, val_sample.prima, val_sample.prima)["successo"] == 0.0


def test_metrics_perception_error_unrequested(val_sample):
    after = _codes_to_idx([r["after"] for r in val_sample.record])
    static_cell = next(
        c for c in range(80)
        if all(int(val_sample.soluzioni[0, k, c]) < 0 for k in range(80) if val_sample.valide[0, k])
    )
    after[0, static_cell] = (int(after[0, static_cell]) + 1) % 29
    res = misure(val_sample, after, val_sample.prima)
    assert res["successo"] == 49 / 50
    assert abs(res["non_richieste_media"] - 1 / 50) < 1e-9


def test_metrics_matches_is_correct(val_sample):
    after = _codes_to_idx([r["after"] for r in val_sample.record])
    after[::3, 0] = 0
    expected = [is_correct(r, [TIPI[i] for i in after[j].tolist()]) for j, r in enumerate(val_sample.record)]
    assert misure(val_sample, after, val_sample.prima)["successo"] == sum(expected) / len(expected)


def test_select_tau(val_sample):
    after = _codes_to_idx([r["after"] for r in val_sample.record])
    changed = after != val_sample.prima
    p = torch.full((50, 80, 29), -5.0).scatter(2, val_sample.prima.unsqueeze(2), 5.0)
    wrong = torch.where(changed, after, (val_sample.prima + 1) % 29)
    n = torch.full((50, 80, 29), -5.0).scatter(2, wrong.unsqueeze(2), 5.0)
    m = torch.where(changed, torch.tensor(1.0), torch.tensor(0.2))
    tau, res = scegli_tau(val_sample, (p, m, n), [0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9])
    assert tau == 0.6
    assert res["successo"] == 1.0
