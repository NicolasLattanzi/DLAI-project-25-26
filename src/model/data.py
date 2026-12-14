import gzip
import json
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import torch

RADICE = Path(__file__).resolve().parents[2]
DATI = RADICE / "data" / "dataset"
TIPI = [t["code"] for t in json.loads((RADICE / "src" / "leveledit" / "types.json").read_text(encoding="utf-8"))]
INDICE = {c: i for i, c in enumerate(TIPI)}
NIENTE = len(TIPI)


def file_vettori(scala):
    nome = "features_dinov3_s16" + ("" if scala == 1 else f"_x{scala}")
    return DATI / f"{nome}.npy"


def per_cella(celle, scala):
    n, _, d = celle.shape
    return np.ascontiguousarray(
        celle.reshape(n, 8, scala, 10, scala, d).transpose(0, 1, 3, 2, 4, 5).reshape(n, 80, scala * scala * d)
    )


def celle_pixel(immagini):
    b = immagini.shape[0]
    return immagini.reshape(b, 8, 16, 10, 16, 3).permute(0, 1, 3, 5, 2, 4).reshape(b, 80, 3, 16, 16)


@dataclass
class Risorse:
    celle: torch.Tensor
    testo: torch.Tensor
    offset: torch.Tensor
    pos_stanza: dict
    pos_frase: dict
    bioma: dict
    immagini: torch.Tensor
    device: str

    @classmethod
    def carica(cls, device="cpu", scala=2, dino=0, flan_dir=None):
        del dino  # Parametro mantenuto opzionale per compatibilita' con chiamanti esterni
        npz = np.load(DATI / "images.npz")
        ids = [str(i) for i in npz["ids"]]
        immagini = torch.from_numpy(npz["images"]).to(device)
        celle = torch.from_numpy(per_cella(np.load(file_vettori(scala)), scala)).to(device)
        flan_path = DATI / "flan_t5" if flan_dir is None else Path(flan_dir)
        meta = json.loads((flan_path / "testi_flan_t5_base.json").read_text(encoding="utf-8"))
        testo = torch.from_numpy(np.load(flan_path / "testi_flan_t5_base.npy")).to(device)
        bioma = {}
        with open(DATI / "rooms.jsonl", encoding="utf-8") as f:
            for riga in f:
                r = json.loads(riga)
                bioma[r["id"]] = r["biome"]
        return cls(
            celle=celle,
            testo=testo,
            offset=torch.tensor(meta["offset"], dtype=torch.long, device=device),
            pos_stanza={s: k for k, s in enumerate(ids)},
            pos_frase={t: k for k, t in enumerate(meta["testi"])},
            bioma=bioma,
            immagini=immagini,
            device=device,
        )


@dataclass
class Esempi:
    stanza: torch.Tensor
    frase: torch.Tensor
    prima: torch.Tensor
    soluzioni: torch.Tensor
    valide: torch.Tensor
    record: list
    bioma: list
    origine: list


def carica_split(nome, ris, limite=None, path=None):
    record = []
    if path is None:
        raw = DATI / f"dataset_{nome}.jsonl"
        file_path = raw if raw.exists() else DATI / f"dataset_{nome}.jsonl.gz"
    else:
        file_path = Path(path)
    apri = gzip.open if file_path.suffix == ".gz" else open
    with apri(file_path, "rt", encoding="utf-8") as f:
        for riga in f:
            if not riga.strip():
                continue
            if limite is not None and len(record) >= limite:
                break
            record.append(json.loads(riga))
    n = len(record)
    prima = np.array([[INDICE[c] for c in r["before"]] for r in record], dtype=np.int64).reshape(n, 80)
    soluzioni = np.full((n, 80, 80), -1, dtype=np.int8)
    valide = np.zeros((n, 80), dtype=bool)
    for i, r in enumerate(record):
        for k, s in enumerate(r["solutions"][:80]):
            valide[i, k] = True
            for y, x, c in s["changes"]:
                soluzioni[i, k, y * 10 + x] = INDICE[c]
    d = ris.device
    return Esempi(
        torch.tensor([ris.pos_stanza[r["base_id"]] for r in record], dtype=torch.long, device=d),
        torch.tensor([ris.pos_frase[r["text"]] for r in record], dtype=torch.long, device=d),
        torch.from_numpy(prima).to(d),
        torch.from_numpy(soluzioni).to(d),
        torch.from_numpy(valide).to(d),
        record,
        [ris.bioma[r["base_id"]] for r in record],
        [r["base_id"].split(":")[0] for r in record],
    )


def prepara_batch(ris, es, idx):
    idx = idx.to(es.stanza.device)
    frasi = es.frase[idx]
    inizio = ris.offset[frasi]
    lunghezza = ris.offset[frasi + 1] - inizio
    passi = torch.arange(int(lunghezza.max()), device=inizio.device)
    pad = passi[None, :] >= lunghezza[:, None]
    pos = torch.where(pad, torch.zeros_like(inizio)[:, None], inizio[:, None] + passi[None, :])
    testo = ris.testo[pos].float()
    testo[pad] = 0
    return {
        "celle": ris.celle[es.stanza[idx]].float(),
        "pixel": celle_pixel(ris.immagini[es.stanza[idx]]),
        "testo": testo,
        "pad": pad,
        "prima": es.prima[idx],
        "soluzioni": es.soluzioni[idx],
        "valide": es.valide[idx],
    }


def bozze(soluzioni, valide, p_completa=0.15):
    """Campiona bozze parziali ribilanciate: p_completa di stati completi, il resto uniforme in 0..m-1."""
    soluzioni = soluzioni.long()
    b, k, c = soluzioni.shape
    dev = soluzioni.device
    scelta = torch.rand(b, k, device=dev).masked_fill(~valide, -1.0).argmax(1)
    ancora = soluzioni[torch.arange(b, device=dev), scelta]
    cambia = ancora >= 0
    m = cambia.sum(1)
    if p_completa is None:
        quante = (torch.rand(b, device=dev) * (m + 1)).long()
    else:
        completa = (torch.rand(b, device=dev) < p_completa) & (m > 0)
        parziale = (torch.rand(b, device=dev) * m.clamp(min=1)).long()
        quante = torch.where(m > 0, torch.where(completa, m, parziale), torch.zeros_like(m))
    chiave = torch.rand(b, c, device=dev).masked_fill(~cambia, 2.0)
    posto = chiave.argsort(1).argsort(1)
    fissate = cambia & (posto < quante[:, None])
    bozza = torch.where(fissate, ancora, torch.full_like(ancora, NIENTE))
    compatibili = valide & ((soluzioni == bozza[:, None, :]) | ~fissate[:, None, :]).all(2)
    return bozza, fissate, compatibili
