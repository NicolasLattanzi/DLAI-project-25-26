import csv
import json
from pathlib import Path

import pytest
import torch

from m1p_v2.data import NIENTE, bozze
from m1p_v2.evaluate import a_giri
from m1p_v2.model import M1Pv2, _indici_relativi_2d
from m1p_v2.train import addestra as train_v2, carica_config as load_cfg_v2, ottimizzatore as opt_v2
from model.model import M1

FEAT_X2 = Path("data/dataset/features_dinov3_s16_x2.npy")


def _count_params(model):
    return sum(p.numel() for p in model.parameters())


# --- M1 ---

def test_m1_param_counts():
    assert _count_params(M1()) == 14_673_851
    assert _count_params(M1(bozza=True)) == 14_673_851 + 30 * 384


def test_m1_x2_input(dummy_inputs):
    m = M1(d_celle=1536).eval()
    assert _count_params(m) == 14_673_851 + (1536 - 384) * 384 + 2 * (1536 - 384)
    p, c, n = m(*dummy_inputs(batch=2, d_cells=1536))
    assert p.shape == (2, 80, 29)
    assert c.shape == (2, 80)
    assert n.shape == (2, 80, 29)


def test_m1_pixel_encoder_params(dummy_inputs, rand_pixels):
    m = M1(d_celle=1536, pixel=256).eval()
    enc = 3 * 32 * 9 + 32 + 32 * 64 * 9 + 64 + 64 * 128 * 9 + 128 + 2048 * 256 + 256
    assert _count_params(m) == _count_params(M1(d_celle=1536)) + enc + 256 * 384 + 2 * 256
    p, c, n = m(*dummy_inputs(batch=2, d_cells=1536), pixel=rand_pixels(2))
    assert p.shape == (2, 80, 29)
    assert c.shape == (2, 80)
    assert n.shape == (2, 80, 29)


def test_m1_pixel_encoder_local(rand_pixels):
    m = M1(pixel=64).eval()
    a, b = rand_pixels(1, 0), rand_pixels(1, 1)
    b[0, 17] = a[0, 17]
    va = m.pixel_enc(a[0].float() / 255)
    vb = m.pixel_enc(b[0].float() / 255)
    assert torch.allclose(va[17], vb[17])
    assert not torch.allclose(va[16], vb[16])


def test_m1_pixel_drop_train_only(dummy_inputs, rand_pixels):
    torch.manual_seed(0)
    m = M1(pixel=64, pixel_drop=0.5, dropout=0.0)
    args = dummy_inputs(batch=2)
    m.eval()
    out_a = m(*args, pixel=rand_pixels(2))
    out_b = m(*args, pixel=rand_pixels(2))
    assert all(torch.equal(x, y) for x, y in zip(out_a, out_b))
    m.train()
    out_c = m(*args, pixel=rand_pixels(2))
    out_d = m(*args, pixel=rand_pixels(2))
    assert not torch.equal(out_c[0], out_d[0])


def test_m1_ignores_pixels_when_disabled(dummy_inputs, rand_pixels):
    torch.manual_seed(0)
    m = M1().eval()
    args = dummy_inputs(batch=1)
    out_no_pix = m(*args)
    out_with_pix = m(*args, pixel=rand_pixels(1))
    assert all(torch.equal(x, y) for x, y in zip(out_no_pix, out_with_pix))


def test_m1_output_shapes(dummy_inputs):
    m = M1().eval()
    p, c, n = m(*dummy_inputs(batch=3, seq_len=12))
    assert p.shape == (3, 80, 29)
    assert c.shape == (3, 80)
    assert n.shape == (3, 80, 29)


def test_m1_draft_input(dummy_inputs):
    m = M1(bozza=True).eval()
    draft = torch.full((2, 80), 29)
    draft[0, 5] = 21
    _, c, _ = m(*dummy_inputs(batch=2, seq_len=7), bozza=draft)
    assert c.shape == (2, 80)


def test_m1_padding_invariance(dummy_inputs):
    torch.manual_seed(0)
    m = M1().eval()
    cells, text, pad = dummy_inputs(batch=1, seq_len=9)
    out_a = m(cells, text, pad)
    text_pad = torch.cat([text, torch.randn(1, 6, 768)], dim=1)
    pad_ext = torch.cat([pad, torch.ones(1, 6, dtype=torch.bool)], dim=1)
    out_b = m(cells, text_pad, pad_ext)
    for x, y in zip(out_a, out_b):
        assert torch.allclose(x, y, atol=1e-5)


# --- M1Pv2 ---

def test_m1pv2_shapes_and_padding(dummy_inputs, rand_pixels):
    torch.manual_seed(0)
    m = M1Pv2().eval()
    cells, text, pad = dummy_inputs(batch=2, d_cells=1536, seq_len=7)
    pix = rand_pixels(2)
    draft = torch.full((2, 80), NIENTE, dtype=torch.long)
    p1, mod1, n1 = m(cells, text, pad, bozza=draft, pixel=pix)
    assert p1.shape == (2, 80, 29)
    assert mod1.shape == (2, 80)
    assert n1.shape == (2, 80, 29)

    text_pad = torch.cat([text, torch.randn(2, 5, 768)], dim=1)
    pad_ext = torch.cat([pad, torch.ones(2, 5, dtype=torch.bool)], dim=1)
    p2, mod2, n2 = m(cells, text_pad, pad_ext, bozza=draft, pixel=pix)
    assert torch.equal(p1, p2)
    assert torch.allclose(mod1, mod2, atol=1e-5)
    assert torch.allclose(n1, n2, atol=1e-5)


def test_m1pv2_perception_independent(dummy_inputs, rand_pixels):
    torch.manual_seed(0)
    m = M1Pv2().eval()
    cells, _, pad = dummy_inputs(batch=2, d_cells=1536, seq_len=6)
    pix = rand_pixels(2)
    d1 = torch.full((2, 80), NIENTE, dtype=torch.long)
    d2 = d1.clone()
    d2[0, 12], d2[1, 44] = 5, 21
    p1, mod1, _ = m(cells, torch.randn(2, 6, 768), pad, bozza=d1, pixel=pix)
    p2, mod2, _ = m(cells, torch.randn(2, 6, 768), pad, bozza=d2, pixel=pix)
    assert torch.equal(p1, p2)
    assert not torch.allclose(mod1, mod2)


def test_m1pv2_no_edit_grad_to_perception(dummy_inputs, rand_pixels):
    torch.manual_seed(0)
    m = M1Pv2(dropout=0.0, pixel_drop=0.0, pixel_aug=False).train()
    cells, text, pad = dummy_inputs(batch=2, d_cells=1536)
    draft = torch.full((2, 80), NIENTE, dtype=torch.long)
    _, mod, new_type = m(cells, text, pad, bozza=draft, pixel=rand_pixels(2))
    (mod.sum() + new_type.sum()).backward()
    for mod_perc in (m.pixel_enc, m.perc_dino_ln, m.perc_px_ln, m.perc_head):
        for p in mod_perc.parameters():
            assert p.grad is None or p.grad.abs().max() == 0
    assert any(p.grad is not None and p.grad.abs().max() > 0 for p in m.blocchi.parameters())


def test_m1pv2_perception_grad_stage1_only(dummy_inputs, rand_pixels):
    torch.manual_seed(0)
    m = M1Pv2(dropout=0.0, pixel_drop=0.0, pixel_aug=False).train()
    cells, text, pad = dummy_inputs(batch=2, d_cells=1536)
    draft = torch.full((2, 80), NIENTE, dtype=torch.long)
    perc, _, _ = m(cells, text, pad, bozza=draft, pixel=rand_pixels(2))
    perc.sum().backward()
    assert any(p.grad is not None and p.grad.abs().max() > 0 for p in m.pixel_enc.parameters())
    assert any(p.grad is not None and p.grad.abs().max() > 0 for p in m.perc_head.parameters())
    assert all(p.grad is None for p in m.blocchi.parameters())


def test_m1pv2_pixel_aug_train_only(rand_pixels):
    torch.manual_seed(0)
    m = M1Pv2(dropout=0.0, pixel_drop=0.5, pixel_aug=True)
    cells = torch.randn(2, 80, 1536)
    pix = rand_pixels(2)
    m.eval()
    assert torch.equal(m.percepisci(cells, pix), m.percepisci(cells, pix))
    assert torch.equal(m._prepara_pixel(pix), pix.float() / 255.0)
    m.train()
    aug = m._prepara_pixel(pix)
    assert aug.min() >= 0.0
    assert aug.max() <= 1.0
    assert not torch.equal(aug, pix.float() / 255.0)
    assert not torch.equal(m.percepisci(cells, pix), m.percepisci(cells, pix))


def test_m1pv2_rel_indices_2d():
    idx = _indici_relativi_2d(8, 10)
    assert idx.shape == (80, 80)
    assert idx.min() == 0
    assert idx.max() == 15 * 19 - 1
    assert (idx.diagonal() == 7 * 19 + 9).all()
    assert idx[2 * 10 + 3, 3 * 10 + 3] == 6 * 19 + 9
    assert idx[4 * 10 + 5, 4 * 10 + 4] == 7 * 19 + 10


def test_m1pv2_optimizer_no_decay():
    m = M1Pv2()
    decay, no_decay = opt_v2(m, 3e-4, 0.05).param_groups
    assert decay["weight_decay"] == 0.05
    assert no_decay["weight_decay"] == 0.0
    no_decay_ids = {id(p) for p in no_decay["params"]}
    for blk in m.blocchi:
        assert id(blk.self_att.rel_bias.weight) in no_decay_ids
    assert id(m.bozza.weight) in no_decay_ids
    assert id(m.passo_emb.weight) in no_decay_ids


def test_m1pv2_draft_sampling():
    torch.manual_seed(0)
    s = torch.full((4, 80, 80), -1, dtype=torch.int8)
    v = torch.zeros(4, 80, dtype=torch.bool)
    s[0, 0, 5] = 3
    v[0, 0] = True
    s[1, 0, 10], s[1, 0, 11] = 4, 5
    s[1, 1, 10], s[1, 1, 12] = 4, 6
    v[1, :2] = True
    s[2, 0, 20], s[2, 0, 21], s[2, 0, 22] = 1, 2, 3
    v[2, 0] = True
    v[3, 0] = True

    c1, c2, c3 = torch.zeros(2), torch.zeros(3), torch.zeros(4)
    for _ in range(4000):
        _, fixed, compat = bozze(s, v, p_completa=0.15)
        assert not (compat & ~v).any()
        assert compat.any(1).all()
        assert not fixed[3].any()
        c1[int(fixed[0].sum())] += 1
        c2[int(fixed[1].sum())] += 1
        c3[int(fixed[2].sum())] += 1

    assert abs(c1[1].item() / 4000 - 0.15) < 0.025
    assert abs(c1[0].item() / 4000 - 0.85) < 0.025
    assert abs(c2[2].item() / 4000 - 0.15) < 0.025
    assert abs(c2[0].item() / 4000 - 0.425) < 0.025
    assert abs(c3[3].item() / 4000 - 0.15) < 0.025
    assert abs(c3[1].item() / 4000 - 0.85 / 3) < 0.025


def test_m1pv2_iterative_cache(dummy_inputs, rand_pixels):
    torch.manual_seed(0)
    m = M1Pv2().eval()
    cells, text, pad = dummy_inputs(batch=2, d_cells=1536)
    pix = rand_pixels(2)
    perc_logits = m.percepisci(cells, pix)
    d1, p1, _, g1 = a_giri(m, cells, text, pad, pix, soglia=0.4, max_giri=5)
    d2, p2, _, g2 = a_giri(m, cells, text, pad, pix, soglia=0.4, max_giri=5, perc_logits=perc_logits)
    assert torch.equal(d1, d2)
    assert torch.equal(p1, p2)
    assert torch.equal(g1, g2)
    assert torch.equal(p1, perc_logits.argmax(-1))


@pytest.mark.skipif(not FEAT_X2.exists(), reason=f"Missing {FEAT_X2}")
def test_m1pv2_mini_run(tmp_path):
    cfg = load_cfg_v2("configs/config_m1p_v2.yaml")
    cfg["addestramento"].update(batch=16, epoche=2, warmup=2, bf16=False)
    cfg["uscita"] = str(tmp_path)
    out_dir = train_v2(cfg, "cpu", limite_train=32, limite_val=16, test=True, limite_test=8)
    for fname in ("config.yaml", "metrics.csv", "groups.jsonl", "best.pt", "summary.json", "test_metrics.json"):
        assert (out_dir / fname).exists()
    with open(out_dir / "metrics.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert "semantic_success" in rows[0]
    assert "turns" in rows[0]
    test_metrics = json.loads((out_dir / "test_metrics.json").read_text(encoding="utf-8"))
    assert set(test_metrics) == {"test_main", "test_compositional", "test_length", "test_ambiguous"}
