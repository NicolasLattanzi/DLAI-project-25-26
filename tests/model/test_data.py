import numpy as np
import torch

from model.data import TIPI, Risorse, carica_split, celle_pixel, per_cella, prepara_batch, solo_segnata


def test_celle_pixel_taglia_le_80_celle_in_ordine():
    img = torch.from_numpy(np.random.default_rng(0).integers(0, 256, (2, 128, 160, 3), dtype=np.uint8))
    out = celle_pixel(img)
    assert out.shape == (2, 80, 3, 16, 16) and out.dtype == torch.uint8
    for b in range(2):
        for y, x in ((0, 0), (3, 7), (7, 9)):
            assert torch.equal(out[b, y * 10 + x], img[b, 16 * y:16 * y + 16, 16 * x:16 * x + 16].permute(2, 0, 1))


def test_batch_porta_i_pixel_della_stanza():
    ris = Risorse.carica("cpu")
    es = carica_split("val", ris, limite=4)
    b = prepara_batch(ris, es, torch.arange(4))
    immagini = np.load("data/dataset/images.npz")["images"]
    assert b["pixel"].shape == (4, 80, 3, 16, 16) and b["pixel"].dtype == torch.uint8
    for i, r in enumerate(es.record):
        k = ris.pos_stanza[r["base_id"]]
        assert torch.equal(b["pixel"][i], celle_pixel(torch.from_numpy(immagini[k:k + 1]))[0])


def test_per_cella_affianca_le_4_patch_di_ogni_cella():
    grezzo = np.zeros((1, 320, 2), dtype=np.float16)
    for r in range(16):
        for c in range(20):
            grezzo[0, r * 20 + c] = (r, c)
    out = per_cella(grezzo, 2)
    assert out.shape == (1, 80, 8)
    for y in range(8):
        for x in range(10):
            assert out[0, y * 10 + x].tolist() == [2 * y, 2 * x, 2 * y, 2 * x + 1, 2 * y + 1, 2 * x, 2 * y + 1, 2 * x + 1]


def test_per_cella_con_scala_1_non_cambia_nulla():
    a = np.random.default_rng(0).standard_normal((3, 80, 5)).astype(np.float16)
    assert np.array_equal(per_cella(a, 1), a)


def test_risorse_x2():
    ris = Risorse.carica("cpu", scala=2)
    F = np.load("data/dataset/features_dinov3_s16_x2.npy", mmap_mode="r")
    assert ris.celle.shape == (5485, 80, 1536)
    for k, y, x in ((0, 0, 0), (1234, 3, 7), (5484, 7, 9)):
        atteso = np.concatenate([F[k, (2 * y + dy) * 20 + 2 * x + dx] for dy in (0, 1) for dx in (0, 1)])
        assert np.array_equal(ris.celle[k, y * 10 + x].numpy(), atteso)


def test_tipi():
    assert len(TIPI) == 29 and TIPI[0] == "_V" and TIPI[22] == "BP" and TIPI[28] == "MM"


def test_val_completa():
    ris = Risorse.carica("cpu")
    es = carica_split("val", ris)
    assert len(es.record) == 976 and es.prima.shape == (976, 80)
    assert es.soluzioni.shape == (976, 80, 80) and es.soluzioni.dtype == torch.int8
    assert es.valide.sum(1).tolist() == [r["n_solutions"] for r in es.record]
    for i in (0, 500, 975):
        r = es.record[i]
        assert es.prima[i].tolist() == [TIPI.index(c) for c in r["before"]]
        for k, s in enumerate(r["solutions"]):
            assert int((es.soluzioni[i, k] >= 0).sum()) == len(s["changes"])
            for y, x, c in s["changes"]:
                assert int(es.soluzioni[i, k, y * 10 + x]) == TIPI.index(c)
    assert set(es.origine) <= {"LA", "Z1", "GEN"}
    assert len(es.bioma) == 976


def test_batch_collega_stanza_e_frase():
    ris = Risorse.carica("cpu")
    es = carica_split("val", ris, limite=8)
    b = prepara_batch(ris, es, torch.arange(8))
    F = np.load("data/dataset/features_dinov3_s16.npy", mmap_mode="r")
    from flan_t5.text_features import carica
    T = carica()
    for i, r in enumerate(es.record):
        assert torch.equal(b["celle"][i], torch.tensor(np.asarray(F[ris.pos_stanza[r["base_id"]]]), dtype=torch.float32))
        v = torch.tensor(np.asarray(T[r["text"]]), dtype=torch.float32)
        n = v.shape[0]
        assert int((~b["pad"][i]).sum()) == n and torch.equal(b["testo"][i, :n], v)
    assert b["celle"].shape == (8, 80, 384) and b["testo"].shape[0] == 8 and b["testo"].shape[2] == 768


def test_solo_segnata():
    ris = Risorse.carica("cpu")
    es = solo_segnata(carica_split("val", ris))
    assert es.valide.sum(1).eq(1).all() and es.valide[:, 0].all()
