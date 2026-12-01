import json
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import torch

RADICE = Path(__file__).resolve().parents[2]
DATI = RADICE / "data" / "dataset"
TIPI = [t["code"] for t in json.loads((RADICE / "src" / "leveledit" / "types.json").read_text(encoding="utf-8"))]
INDICE = {c: i for i, c in enumerate(TIPI)}


BLOCCHI_DINO = 12


def file_vettori(scala, congelati=None):
    nome = "features_dinov3_s16" + ("" if scala == 1 else f"_x{scala}")
    return DATI / (nome + ("" if congelati is None else f"_prefix{congelati}") + ".npy")


def per_cella(celle, scala):
    n, _, d = celle.shape
    return np.ascontiguousarray(
        celle.reshape(n, 8, scala, 10, scala, d).transpose(0, 1, 3, 2, 4, 5).reshape(n, 80, scala * scala * d))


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
    def carica(cls, device="cpu", scala=1, dino=0):
        npz = np.load(DATI / "images.npz")
        ids = [str(i) for i in npz["ids"]]
        immagini = torch.from_numpy(npz["images"]).to(device)
        if dino:
            celle = torch.from_numpy(np.load(file_vettori(scala, BLOCCHI_DINO - dino))).to(device)
        else:
            celle = torch.from_numpy(per_cella(np.load(file_vettori(scala)), scala)).to(device)
        meta = json.loads((DATI / "flan_t5" / "testi_flan_t5_base.json").read_text(encoding="utf-8"))
        testo = torch.from_numpy(np.load(DATI / "flan_t5" / "testi_flan_t5_base.npy")).to(device)
        bioma = {}
        with open(DATI / "rooms.jsonl", encoding="utf-8") as f:
            for riga in f:
                r = json.loads(riga)
                bioma[r["id"]] = r["biome"]
        return cls(celle=celle, testo=testo, offset=torch.tensor(meta["offset"], dtype=torch.long, device=device),
                   pos_stanza={s: k for k, s in enumerate(ids)}, pos_frase={t: k for k, t in enumerate(meta["testi"])},
                   bioma=bioma, immagini=immagini, device=device)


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


def carica_split(nome, ris, limite=None):
    record = []
    with open(DATI / f"dataset_{nome}.jsonl", encoding="utf-8") as f:
        for riga in f:
            if limite is not None and len(record) >= limite:
                break
            record.append(json.loads(riga))
    n = len(record)
    prima = np.array([[INDICE[c] for c in r["before"]] for r in record], dtype=np.int64).reshape(n, 80)
    soluzioni = np.full((n, 80, 80), -1, dtype=np.int8)
    valide = np.zeros((n, 80), dtype=bool)
    for i, r in enumerate(record):
        for k, s in enumerate(r["solutions"]):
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


def solo_segnata(es):
    valide = es.valide.clone()
    valide[:, 1:] = False
    return replace(es, valide=valide)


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

def campiona_bozze(soluzioni, valide, p_vuota=0.25):
    """
    soluzioni: (B, K, 80) long con -1 dove non cambia, 0..28 per il nuovo tipo.
    valide:    (B, K) bool.
    Ritorna:
      bozza:         (B, 80) long, valori in 0..28 se fissata, len(TIPI) (=29) se non fissata.
      fissate:       (B, 80) bool, True dove la cella e' gia' nella bozza.
      compatibili:   (B, K) bool, soluzioni valide che includono tutti i cambi della bozza.
    """
    B, K, C = soluzioni.shape
    device = soluzioni.device
    vuoto_idx = len(TIPI)
    bozza = torch.full((B, C), vuoto_idx, dtype=torch.long, device=device)
    fissate = torch.zeros((B, C), dtype=torch.bool, device=device)
    compatibili = valide.clone()

    for b in range(B):
        idx_valide = valide[b].nonzero(as_tuple=True)[0]
        if len(idx_valide) == 0:
            compatibili[b] = False
            continue

        k_ancora = int(idx_valide[torch.randint(len(idx_valide), (1,), device=device)].item())
        sol_ancora = soluzioni[b, k_ancora]
        celle_mod = (sol_ancora >= 0).nonzero(as_tuple=True)[0]

        if len(celle_mod) > 0 and torch.rand(1, device=device).item() >= p_vuota:
            n_fissare = int(torch.randint(1, len(celle_mod) + 1, (1,), device=device).item())
            perm = celle_mod[torch.randperm(len(celle_mod), device=device)]
            scelte = perm[:n_fissare]
            bozza[b, scelte] = sol_ancora[scelte]
            fissate[b, scelte] = True

        if fissate[b].any():
            for k in idx_valide:
                ki = int(k.item())
                ok = (soluzioni[b, ki, fissate[b]] == bozza[b, fissate[b]]).all().item()
                compatibili[b, ki] = bool(ok)
            if not compatibili[b].any():
                compatibili[b, k_ancora] = True

    return bozza, fissate, compatibili