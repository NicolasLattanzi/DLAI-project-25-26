from dataclasses import replace

import torch

from leveledit.evaluate import is_correct
from model.data import TIPI, prepara_batch


def griglia(percezione, modifica, nuovo, tau):
    return torch.where(torch.sigmoid(modifica.float()) > tau, nuovo.argmax(-1), percezione.argmax(-1))


@torch.no_grad()
def predici(modello, ris, es, batch=512):
    modello.eval()
    n = len(es.record)
    uscite = ([], [], [])
    for a in range(0, n, batch):
        b = prepara_batch(ris, es, torch.arange(a, min(a + batch, n)))
        for lista, x in zip(uscite, modello(b["celle"], b["testo"], b["pad"], pixel=b["pixel"])):
            lista.append(x.float().cpu())
    return tuple(torch.cat(lista) for lista in uscite)


def misure(es, pred, perc):
    pred, perc = pred.cpu(), perc.cpu()
    prima, soluzioni, valide = es.prima.cpu(), es.soluzioni.cpu().long(), es.valide.cpu()
    n = len(es.record)
    giuste = sum(is_correct(r, [TIPI[i] for i in pred[j].tolist()]) for j, r in enumerate(es.record))
    perc_ok = perc == prima
    cambiata = pred != prima
    in_soluzione = ((soluzioni >= 0) & valide[:, :, None]).any(1)
    tipo_ok = ((soluzioni == pred[:, None, :]) & valide[:, :, None]).any(1)
    non_richieste = (cambiata & ~in_soluzione).sum(1)
    cambi_giusti = cambiata & in_soluzione
    return {
        "successo": giuste / n,
        "perc_celle": perc_ok.sum().item() / perc_ok.numel(),
        "perc_stanze": perc_ok.all(1).sum().item() / n,
        "non_richieste_media": non_richieste.sum().item() / n,
        "zero_non_richieste": (non_richieste == 0).sum().item() / n,
        "cambi_in_soluzione": cambi_giusti.sum().item() / n,
        "tipo_giusto": (tipo_ok & cambi_giusti).sum().item() / max(cambi_giusti.sum().item(), 1),
    }


def parte(es, indici):
    t = torch.tensor(indici, dtype=torch.long, device=es.stanza.device)
    return replace(es, stanza=es.stanza[t], frase=es.frase[t], prima=es.prima[t], soluzioni=es.soluzioni[t],
                   valide=es.valide[t], record=[es.record[i] for i in indici],
                   bioma=[es.bioma[i] for i in indici], origine=[es.origine[i] for i in indici])


def misure_per_gruppo(es, pred, perc, chiave):
    valori = getattr(es, chiave)
    out = {}
    for g in sorted(set(valori)):
        indici = [i for i, v in enumerate(valori) if v == g]
        t = torch.tensor(indici, dtype=torch.long)
        out[g] = misure(parte(es, indici), pred.cpu()[t], perc.cpu()[t])
    return out


def scegli_tau(es, uscite, soglie):
    p, m, n = uscite
    perc = p.argmax(-1)
    migliore = None
    for tau in soglie:
        g = misure(es, griglia(p, m, n, tau), perc)
        if migliore is None or g["successo"] > migliore[1]["successo"]:
            migliore = (tau, g)
    return migliore


@torch.no_grad()
def predici_m1p(modello, ris, es, tau, max_giri=16, batch=512):
    modello.eval()
    n = len(es.record)
    vuoto_idx = len(TIPI)
    out_perc, out_mod, out_nuovo, out_giri = [], [], [], []

    for a in range(0, n, batch):
        b = prepara_batch(ris, es, torch.arange(a, min(a + batch, n)))
        celle, pixel, testo, pad = b["celle"], b["pixel"], b["testo"], b["pad"]
        bs, n_celle = celle.shape[0], 80
        device = celle.device

        bozza = torch.full((bs, n_celle), vuoto_idx, dtype=torch.long, device=device)
        fissate = torch.zeros((bs, n_celle), dtype=torch.bool, device=device)
        giri = torch.zeros(bs, dtype=torch.long, device=device)

        p_logits, m_logits, n_logits = None, None, None
        for _ in range(max_giri):
            p_logits, m_logits, n_logits = modello(celle, testo, pad, bozza=bozza, pixel=pixel)
            p_mod = torch.sigmoid(m_logits.float()).masked_fill(fissate, -1.0)
            val_max, idx_max = p_mod.max(dim=1)
            attivi = val_max > tau
            if not attivi.any():
                break
            nuovi_tipi = n_logits.float().argmax(dim=-1)
            for i in attivi.nonzero(as_tuple=True)[0].tolist():
                c = int(idx_max[i].item())
                bozza[i, c] = nuovi_tipi[i, c]
                fissate[i, c] = True
                giri[i] += 1

        if p_logits is None:
            p_logits, m_logits, n_logits = modello(celle, testo, pad, bozza=bozza, pixel=pixel)

        # Forza la predizione finale sulle celle gia' fissate nella bozza
        pred_tipi = n_logits.float().argmax(dim=-1)
        m_finale = m_logits.float().clone()
        p_finale = p_logits.float().clone()
        if fissate.any():
            m_finale = torch.where(fissate, torch.full_like(m_finale, 10.0), m_finale)
            p_finale.scatter_(-1, bozza.clamp(max=len(TIPI) - 1).unsqueeze(-1), 10.0)

        out_perc.append(p_finale.cpu())
        out_mod.append(m_finale.cpu())
        out_nuovo.append(pred_tipi.cpu())
        out_giri.append(giri.cpu())

    return (
        torch.cat(out_perc),
        torch.cat(out_mod),
        torch.cat(out_nuovo),
        torch.cat(out_giri),
    )