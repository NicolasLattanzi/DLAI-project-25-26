from dataclasses import replace

import torch

from leveledit.evaluate import contesto, is_correct
from leveledit.evaluate import griglia as griglia_codici
from leveledit.instructions.programs import program_from_dict
from leveledit.instructions.verifier import verify
from model.data import NIENTE, TIPI, prepara_batch


def semantico(r, dopo):
    basi, libs = contesto()
    base = basi[r["base_id"]]
    return verify(base, program_from_dict(r["program"]), griglia_codici(dopo), libs[base.gfx_group])[0]


def misure(es, pred, perc):
    pred, perc = pred.cpu(), perc.cpu()
    prima, soluzioni, valide = es.prima.cpu(), es.soluzioni.cpu().long(), es.valide.cpu()
    n = len(es.record)
    dopo = [[TIPI[i] for i in pred[j].tolist()] for j in range(n)]
    esatte = [is_correct(r, d) for r, d in zip(es.record, dopo)]
    giuste = sum(esatte)
    semantiche = sum(e or semantico(r, d) for e, r, d in zip(esatte, es.record, dopo))
    perc_ok = perc == prima
    cambiata = pred != prima
    in_soluzione = ((soluzioni >= 0) & valide[:, :, None]).any(1)
    tipo_ok = ((soluzioni == pred[:, None, :]) & valide[:, :, None]).any(1)
    non_richieste = (cambiata & ~in_soluzione).sum(1)
    cambi_giusti = cambiata & in_soluzione
    return {
        "successo": giuste / n,
        "successo_semantico": semantiche / n,
        "perc_celle": perc_ok.sum().item() / perc_ok.numel(),
        "perc_stanze": perc_ok.all(1).sum().item() / n,
        "non_richieste_media": non_richieste.sum().item() / n,
        "zero_non_richieste": (non_richieste == 0).sum().item() / n,
        "cambi_in_soluzione": cambi_giusti.sum().item() / n,
        "tipo_giusto": (tipo_ok & cambi_giusti).sum().item() / max(cambi_giusti.sum().item(), 1),
    }


def parte(es, indici):
    t = torch.tensor(indici, dtype=torch.long, device=es.stanza.device)
    return replace(
        es,
        stanza=es.stanza[t],
        frase=es.frase[t],
        prima=es.prima[t],
        soluzioni=es.soluzioni[t],
        valide=es.valide[t],
        record=[es.record[i] for i in indici],
        bioma=[es.bioma[i] for i in indici],
        origine=[es.origine[i] for i in indici],
    )


def misure_per_gruppo(es, pred, perc, chiave):
    valori = getattr(es, chiave)
    out = {}
    for g in sorted(set(valori)):
        indici = [i for i, v in enumerate(valori) if v == g]
        t = torch.tensor(indici, dtype=torch.long)
        out[g] = misure(parte(es, indici), pred.cpu()[t], perc.cpu()[t])
    return out


@torch.no_grad()
def a_giri(modello, celle, testo, pad, pixel, soglia, max_giri=80, perc_logits=None):
    b = celle.shape[0]
    dev = celle.device
    if perc_logits is None:
        perc_logits = modello.percepisci(celle, pixel)
    perc = perc_logits.argmax(-1)
    bozza = torch.full((b, 80), NIENTE, dtype=torch.long, device=dev)
    prob = torch.zeros(b, 80, device=dev)
    giri = torch.zeros(b, dtype=torch.long, device=dev)
    attivi = torch.arange(b, device=dev)
    while len(attivi):
        m, n = modello.modifica_da_stato(
            celle[attivi], perc_logits[attivi], testo[attivi], pad[attivi], bozza=bozza[attivi]
        )
        fissate = bozza[attivi] != NIENTE
        s = torch.sigmoid(m.float())
        prob[attivi] = torch.where(fissate, prob[attivi], s)
        migliore, cella = s.masked_fill(fissate, -1.0).max(1)
        avanti = (migliore > soglia) & (giri[attivi] < max_giri)
        riga = torch.arange(len(attivi), device=dev)[avanti]
        attivi, cella = attivi[avanti], cella[avanti]
        bozza[attivi, cella] = n[riga, cella].argmax(-1)
        giri[attivi] += 1
    return torch.where(bozza != NIENTE, bozza, perc), perc, prob, giri


@torch.no_grad()
def calcola_percezione(modello, ris, es, batch=512):
    modello.eval()
    n = len(es.record)
    out = []
    for a in range(0, n, batch):
        b = prepara_batch(ris, es, torch.arange(a, min(a + batch, n)))
        out.append(modello.percepisci(b["celle"], b["pixel"]))
    return torch.cat(out, dim=0)


@torch.no_grad()
def predici_giri(modello, ris, es, soglia, batch=512, perc_cache=None):
    modello.eval()
    n = len(es.record)
    uscite = ([], [], [])
    for a in range(0, n, batch):
        fine = min(a + batch, n)
        b = prepara_batch(ris, es, torch.arange(a, fine))
        pl = None if perc_cache is None else perc_cache[a:fine]
        dopo, perc, _, giri = a_giri(modello, b["celle"], b["testo"], b["pad"], b["pixel"], soglia, perc_logits=pl)
        for lista, x in zip(uscite, (dopo, perc, giri)):
            lista.append(x.cpu())
    return tuple(torch.cat(lista) for lista in uscite)


def valuta(modello, ris, es, soglie):
    """Evaluate all thresholds and tie-break near-ties in favor of semantic accuracy & mid-range tau (~0.55)."""
    perc_cache = calcola_percezione(modello, ris, es)
    candidati = []
    for soglia in soglie:
        pred, perc, giri = predici_giri(modello, ris, es, soglia, perc_cache=perc_cache)
        mis = misure(es, pred, perc)
        candidati.append((soglia, mis, pred, perc, giri))
    max_succ = max(c[1]["successo"] for c in candidati)
    vicini = [c for c in candidati if c[1]["successo"] >= max_succ - 0.002]
    return max(vicini, key=lambda c: (c[1]["successo_semantico"], -abs(c[0] - 0.55)))


valuta_calibrata = valuta
