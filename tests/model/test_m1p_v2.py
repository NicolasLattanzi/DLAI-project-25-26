import csv
import json

import torch

from m1p_v2.data import NIENTE, bozze
from m1p_v2.evaluate import a_giri
from m1p_v2.loss import loss_m1
from m1p_v2.model import M1Pv2, _indici_relativi_2d
from m1p_v2.train import addestra, carica_config, ottimizzatore


def pixel_casuali(b, seed=0):
    return torch.randint(0, 256, (b, 80, 3, 16, 16), dtype=torch.uint8, generator=torch.Generator().manual_seed(seed))


def test_forme_e_padding():
    torch.manual_seed(0)
    m = M1Pv2().eval()
    celle = torch.randn(2, 80, 1536)
    pix = pixel_casuali(2)
    testo = torch.randn(2, 7, 768)
    pad = torch.zeros(2, 7, dtype=torch.bool)
    bozza = torch.full((2, 80), NIENTE, dtype=torch.long)
    p1, mod1, n1 = m(celle, testo, pad, bozza=bozza, pixel=pix)
    assert p1.shape == (2, 80, 29) and mod1.shape == (2, 80) and n1.shape == (2, 80, 29)
    testo2 = torch.cat([testo, torch.randn(2, 5, 768)], dim=1)
    pad2 = torch.cat([pad, torch.ones(2, 5, dtype=torch.bool)], dim=1)
    p2, mod2, n2 = m(celle, testo2, pad2, bozza=bozza, pixel=pix)
    assert torch.equal(p1, p2)
    assert torch.allclose(mod1, mod2, atol=1e-5)
    assert torch.allclose(n1, n2, atol=1e-5)


def test_percezione_indipendente_da_testo_e_bozza():
    torch.manual_seed(0)
    m = M1Pv2().eval()
    celle = torch.randn(2, 80, 1536)
    pix = pixel_casuali(2)
    pad = torch.zeros(2, 6, dtype=torch.bool)
    b1 = torch.full((2, 80), NIENTE, dtype=torch.long)
    b2 = b1.clone()
    b2[0, 12] = 5
    b2[1, 44] = 21
    p1, mod1, _ = m(celle, torch.randn(2, 6, 768), pad, bozza=b1, pixel=pix)
    p2, mod2, _ = m(celle, torch.randn(2, 6, 768), pad, bozza=b2, pixel=pix)
    assert torch.equal(p1, p2)
    assert not torch.allclose(mod1, mod2)


def test_nessun_gradiente_da_editing_verso_percezione():
    torch.manual_seed(0)
    m = M1Pv2(dropout=0.0, pixel_drop=0.0, pixel_aug=False).train()
    celle = torch.randn(2, 80, 1536)
    pix = pixel_casuali(2)
    testo = torch.randn(2, 5, 768)
    pad = torch.zeros(2, 5, dtype=torch.bool)
    bozza = torch.full((2, 80), NIENTE, dtype=torch.long)
    perc, mod, nuovo = m(celle, testo, pad, bozza=bozza, pixel=pix)
    (mod.sum() + nuovo.sum()).backward()
    for mod_perc in (m.pixel_enc, m.perc_dino_ln, m.perc_px_ln, m.perc_head):
        for p in mod_perc.parameters():
            assert p.grad is None or p.grad.abs().max() == 0
    assert any(p.grad is not None and p.grad.abs().max() > 0 for p in m.blocchi.parameters())


def test_gradiente_percezione_aggiorna_solo_stadio1():
    torch.manual_seed(0)
    m = M1Pv2(dropout=0.0, pixel_drop=0.0, pixel_aug=False).train()
    celle = torch.randn(2, 80, 1536)
    pix = pixel_casuali(2)
    testo = torch.randn(2, 5, 768)
    pad = torch.zeros(2, 5, dtype=torch.bool)
    perc, _, _ = m(celle, testo, pad, bozza=torch.full((2, 80), NIENTE, dtype=torch.long), pixel=pix)
    perc.sum().backward()
    assert any(p.grad is not None and p.grad.abs().max() > 0 for p in m.pixel_enc.parameters())
    assert any(p.grad is not None and p.grad.abs().max() > 0 for p in m.perc_head.parameters())
    assert all(p.grad is None for p in m.blocchi.parameters())


def test_pixel_aug_e_drop_solo_in_train():
    torch.manual_seed(0)
    m = M1Pv2(dropout=0.0, pixel_drop=0.5, pixel_aug=True)
    celle = torch.randn(2, 80, 1536)
    pix = pixel_casuali(2)
    m.eval()
    assert torch.equal(m.percepisci(celle, pix), m.percepisci(celle, pix))
    assert torch.equal(m._prepara_pixel(pix), pix.float() / 255.0)
    m.train()
    x_aug = m._prepara_pixel(pix)
    assert x_aug.min() >= 0.0 and x_aug.max() <= 1.0 and not torch.equal(x_aug, pix.float() / 255.0)
    assert not torch.equal(m.percepisci(celle, pix), m.percepisci(celle, pix))


def test_indici_relativi_2d():
    idx = _indici_relativi_2d(8, 10)
    assert idx.shape == (80, 80)
    assert idx.min() == 0 and idx.max() == 15 * 19 - 1
    centro = 7 * 19 + 9
    assert (idx.diagonal() == centro).all()
    # cella (2, 3) rispetto a (3, 3) => dy=-1, dx=0 (sopra)
    assert idx[2 * 10 + 3, 3 * 10 + 3] == (6 * 19 + 9)
    # cella (4, 5) rispetto a (4, 4) => dy=0, dx=+1 (a destra)
    assert idx[4 * 10 + 5, 4 * 10 + 4] == (7 * 19 + 10)


def test_ottimizzatore_esclude_rel_bias_e_norm():
    m = M1Pv2()
    opt = ottimizzatore(m, 3e-4, 0.05)
    con, senza = opt.param_groups
    assert con["weight_decay"] == 0.05 and senza["weight_decay"] == 0.0
    ids_senza = {id(p) for p in senza["params"]}
    for b in m.blocchi:
        assert id(b.self_att.rel_bias.weight) in ids_senza
    assert id(m.bozza.weight) in ids_senza and id(m.passo_emb.weight) in ids_senza


def test_bozze_ribilanciate_distribuzione_e_compatibilita():
    torch.manual_seed(0)
    s = torch.full((4, 80, 80), -1, dtype=torch.int8)
    v = torch.zeros(4, 80, dtype=torch.bool)
    s[0, 0, 5] = 3  # m = 1
    v[0, 0] = True
    s[1, 0, 10], s[1, 0, 11] = 4, 5  # m = 2
    s[1, 1, 10], s[1, 1, 12] = 4, 6
    v[1, :2] = True
    s[2, 0, 20], s[2, 0, 21], s[2, 0, 22] = 1, 2, 3  # m = 3
    v[2, 0] = True
    v[3, 0] = True  # m = 0

    c1, c2, c3 = torch.zeros(2), torch.zeros(3), torch.zeros(4)
    for _ in range(4000):
        bozza, fissate, compatibili = bozze(s, v, p_completa=0.15)
        assert not (compatibili & ~v).any() and compatibili.any(1).all()
        assert not fissate[3].any()
        c1[int(fissate[0].sum())] += 1
        c2[int(fissate[1].sum())] += 1
        c3[int(fissate[2].sum())] += 1

    assert abs(c1[1].item() / 4000 - 0.15) < 0.025 and abs(c1[0].item() / 4000 - 0.85) < 0.025
    assert abs(c2[2].item() / 4000 - 0.15) < 0.025 and abs(c2[0].item() / 4000 - 0.425) < 0.025
    assert abs(c3[3].item() / 4000 - 0.15) < 0.025 and abs(c3[1].item() / 4000 - 0.85 / 3) < 0.025


def test_a_giri_percezione_fissa_e_cache():
    torch.manual_seed(0)
    m = M1Pv2().eval()
    celle = torch.randn(2, 80, 1536)
    pix = pixel_casuali(2)
    testo = torch.randn(2, 5, 768)
    pad = torch.zeros(2, 5, dtype=torch.bool)
    pl = m.percepisci(celle, pix)
    d1, p1, pr1, g1 = a_giri(m, celle, testo, pad, pix, soglia=0.4, max_giri=5)
    d2, p2, pr2, g2 = a_giri(m, celle, testo, pad, pix, soglia=0.4, max_giri=5, perc_logits=pl)
    assert torch.equal(d1, d2) and torch.equal(p1, p2) and torch.equal(g1, g2)
    assert torch.equal(p1, pl.argmax(-1))


def test_mini_run_end_to_end(tmp_path):
    c = carica_config("configs/model_conf_m1p_v2.yaml")
    c["addestramento"].update(batch=16, epoche=2, warmup=2, bf16=False)
    c["uscita"] = str(tmp_path)
    p = addestra(c, "cpu", limite_train=32, limite_val=16, test=True, limite_test=8)
    for f in ("config.yaml", "metrics.csv", "groups.jsonl", "best.pt", "summary.json", "test_metrics.json"):
        assert (p / f).exists()
    with open(p / "metrics.csv", encoding="utf-8") as f:
        righe = list(csv.DictReader(f))
    assert len(righe) == 2 and "semantic_success" in righe[0] and "turns" in righe[0]
    tm = json.loads((p / "test_metrics.json").read_text(encoding="utf-8"))
    assert set(tm) == {"test_main", "test_compositional", "test_length", "test_ambiguous"}
