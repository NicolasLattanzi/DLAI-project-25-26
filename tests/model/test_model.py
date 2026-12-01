import numpy as np
import pytest
import torch

from model.data import file_vettori, per_cella
from model.model import M1


def conta(m):
    return sum(p.numel() for p in m.parameters())


def test_parametri():
    assert conta(M1()) == 14_673_851
    assert conta(M1(bozza=True)) == 14_673_851 + 30 * 384


def test_ingresso_x2():
    m = M1(d_celle=1536).eval()
    assert conta(m) == 14_673_851 + (1536 - 384) * 384 + 2 * (1536 - 384)
    p, c, n = m(torch.randn(2, 80, 1536), torch.randn(2, 5, 768), torch.zeros(2, 5, dtype=torch.bool))
    assert p.shape == (2, 80, 29) and c.shape == (2, 80) and n.shape == (2, 80, 29)


def pixel_casuali(b, seed=0):
    return torch.randint(0, 256, (b, 80, 3, 16, 16), dtype=torch.uint8, generator=torch.Generator().manual_seed(seed))


def test_encoder_dei_pixel_parametri_e_forme():
    m = M1(d_celle=1536, pixel=256).eval()
    enc = 3 * 32 * 9 + 32 + 32 * 64 * 9 + 64 + 64 * 128 * 9 + 128 + 2048 * 256 + 256
    assert conta(m) == conta(M1(d_celle=1536)) + enc + 256 * 384 + 2 * 256
    p, c, n = m(torch.randn(2, 80, 1536), torch.randn(2, 5, 768), torch.zeros(2, 5, dtype=torch.bool), pixel=pixel_casuali(2))
    assert p.shape == (2, 80, 29) and c.shape == (2, 80) and n.shape == (2, 80, 29)


def test_encoder_dei_pixel_guarda_solo_la_sua_cella():
    m = M1(pixel=64).eval()
    a, b = pixel_casuali(1, 0), pixel_casuali(1, 1)
    b[0, 17] = a[0, 17]
    va = m.pixel_enc(a[0].float() / 255)
    vb = m.pixel_enc(b[0].float() / 255)
    assert torch.allclose(va[17], vb[17]) and not torch.allclose(va[16], vb[16])


def test_spegnimento_dei_pixel_solo_in_addestramento():
    torch.manual_seed(0)
    m = M1(pixel=64, pixel_drop=0.5, dropout=0.0)
    args = (torch.randn(2, 80, 384), torch.randn(2, 5, 768), torch.zeros(2, 5, dtype=torch.bool))
    m.eval()
    a = m(*args, pixel=pixel_casuali(2))
    b = m(*args, pixel=pixel_casuali(2))
    assert all(torch.equal(x, y) for x, y in zip(a, b))
    m.train()
    c = m(*args, pixel=pixel_casuali(2))
    d = m(*args, pixel=pixel_casuali(2))
    assert not torch.equal(c[0], d[0])


def test_modello_senza_pixel_li_ignora():
    torch.manual_seed(0)
    m = M1().eval()
    args = (torch.randn(1, 80, 384), torch.randn(1, 5, 768), torch.zeros(1, 5, dtype=torch.bool))
    assert all(torch.equal(x, y) for x, y in zip(m(*args), m(*args, pixel=pixel_casuali(1))))


def test_modello_con_dino_sbloccato():
    m = M1(d_celle=1536, pixel=256, dino=2, scala=2).eval()
    assert conta(m) == conta(M1(d_celle=1536, pixel=256)) + sum(p.numel() for p in m.dino.parameters())
    assert len(m.dino.blocchi) == 2 and all(p.requires_grad for p in m.dino.parameters())
    assert m.forma_ingresso == (325, 384) and M1(d_celle=1536).forma_ingresso == (80, 1536)
    p, c, n = m(torch.randn(2, 325, 384), torch.randn(2, 5, 768), torch.zeros(2, 5, dtype=torch.bool), pixel=pixel_casuali(2))
    assert p.shape == (2, 80, 29) and c.shape == (2, 80) and n.shape == (2, 80, 29)


def test_dino_sbloccato_richiede_d_celle_giusto():
    with pytest.raises(ValueError):
        M1(d_celle=384, dino=2, scala=2)


def test_dino_sbloccato_parte_uguale_al_modello_2x():
    torch.manual_seed(0)
    base = M1(d_celle=1536, pixel=256).eval()
    m = M1(d_celle=1536, pixel=256, dino=2, scala=2).eval()
    r = m.load_state_dict(base.state_dict(), strict=False)
    assert r.missing_keys and all(k.startswith("dino.") for k in r.missing_keys) and not r.unexpected_keys
    idx = [0, 3000]
    P = torch.from_numpy(np.array(np.load(file_vettori(2, 10), mmap_mode="r")[idx])).float()
    F = torch.from_numpy(per_cella(np.array(np.load(file_vettori(2), mmap_mode="r")[idx]), 2)).float()
    testo, pad, pix = torch.randn(2, 6, 768), torch.zeros(2, 6, dtype=torch.bool), pixel_casuali(2)
    with torch.no_grad():
        a = base(F, testo, pad, pixel=pix)
        b = m(P, testo, pad, pixel=pix)
    for x, y in zip(a, b):
        assert (x - y).abs().max() < 1e-2 * x.abs().max()
    assert (a[0].argmax(-1) == b[0].argmax(-1)).all()


def test_forme():
    m = M1().eval()
    p, c, n = m(torch.randn(3, 80, 384), torch.randn(3, 12, 768), torch.zeros(3, 12, dtype=torch.bool))
    assert p.shape == (3, 80, 29) and c.shape == (3, 80) and n.shape == (3, 80, 29)


def test_bozza():
    m = M1(bozza=True).eval()
    b = torch.full((2, 80), 29)
    b[0, 5] = 21
    p, c, n = m(torch.randn(2, 80, 384), torch.randn(2, 7, 768), torch.zeros(2, 7, dtype=torch.bool), bozza=b)
    assert c.shape == (2, 80)


def test_padding_non_cambia_le_uscite():
    torch.manual_seed(0)
    m = M1().eval()
    celle, testo = torch.randn(1, 80, 384), torch.randn(1, 9, 768)
    a = m(celle, testo, torch.zeros(1, 9, dtype=torch.bool))
    testo2 = torch.cat([testo, torch.randn(1, 6, 768)], 1)
    pad2 = torch.cat([torch.zeros(1, 9, dtype=torch.bool), torch.ones(1, 6, dtype=torch.bool)], 1)
    b = m(celle, testo2, pad2)
    for x, y in zip(a, b):
        assert torch.allclose(x, y, atol=1e-5)
