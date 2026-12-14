import argparse
import csv
import json
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
import torch
import yaml
from torch import nn
from tqdm import tqdm

from model.data import RADICE, Risorse, bozze, carica_split, prepara_batch
from model.evaluate import misure, misure_per_gruppo, predici_giri, valuta
from model.loss import loss_m1
from model.model import da_config

NOMI = {
    "successo": "success",
    "successo_semantico": "semantic_success",
    "perc_celle": "perception_cells",
    "perc_stanze": "perception_rooms",
    "non_richieste_media": "unrequested_per_example",
    "zero_non_richieste": "zero_unrequested",
    "cambi_in_soluzione": "changes_in_solution",
    "tipo_giusto": "right_type",
}
BIOMI = {"aperto": "open", "caverne": "caves", "case": "houses", "dungeon": "dungeon"}
TEST = ("test_main", "test_compositional", "test_length", "test_ambiguous")
RIGA = "=" * 78


def carica_config(path):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def fattore_lr(passo, warmup, totale):
    if passo < warmup:
        return passo / warmup
    return 0.5 * (1 + math.cos(math.pi * min(passo - warmup, totale - warmup) / max(totale - warmup, 1)))


def ottimizzatore(modello, lr, weight_decay):
    no_decay_mods = {id(p) for m in modello.modules() if isinstance(m, (nn.Embedding, nn.LayerNorm)) for p in m.parameters()}
    con, senza = [], []
    for p in modello.parameters():
        if p.ndim < 2 or id(p) in no_decay_mods:
            senza.append(p)
        else:
            con.append(p)
    return torch.optim.AdamW([{"params": con, "weight_decay": weight_decay}, {"params": senza, "weight_decay": 0.0}], lr=lr)


def semi(seed):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)


def inglese(m):
    return {NOMI[k]: v for k, v in m.items()}


def gruppi_inglese(val, pred, perc):
    return {
        "biome": {BIOMI.get(k, k): inglese(v) for k, v in misure_per_gruppo(val, pred, perc, "bioma").items()},
        "origin": {k: inglese(v) for k, v in misure_per_gruppo(val, pred, perc, "origine").items()},
    }


def scrivi(testo=""):
    tqdm.write(testo, file=sys.stdout)
    sys.stdout.flush()


def _risolvi_opzionale(valore):
    if not valore:
        return None
    p = Path(valore)
    return p if p.is_absolute() else RADICE / p


def prepara(conf, device, limite_train):
    semi(conf["seed"])
    flan_dir = _risolvi_opzionale(conf.get("flan_dir"))
    train_jsonl = _risolvi_opzionale(conf.get("train_jsonl"))
    ris = Risorse.carica(device, conf.get("scala", 2), flan_dir=flan_dir)
    train = carica_split("train", ris, limite_train, path=train_jsonl)
    modello = da_config(conf).to(device)
    if tuple(ris.celle.shape[1:]) != modello.forma_ingresso:
        raise ValueError(f"attese celle {modello.forma_ingresso}, caricate {tuple(ris.celle.shape[1:])}")
    a = conf["addestramento"]
    return ris, train, modello, ottimizzatore(modello, a["lr"], a["weight_decay"])


def passo(modello, opt, b, a, bf16):
    p_comp = a.get("p_completa", 0.15)
    bozza, fissate, valide = bozze(b["soluzioni"], b["valide"], p_completa=p_comp)
    with torch.autocast(device_type="cuda", dtype=torch.bfloat16, enabled=bf16):
        uscite = modello(b["celle"], b["testo"], b["pad"], bozza=bozza, pixel=b["pixel"])
    loss, parti = loss_m1(*uscite, b["prima"], b["soluzioni"], valide, a["pos_weight"], fissate)
    opt.zero_grad(set_to_none=True)
    loss.backward()
    nn.utils.clip_grad_norm_(modello.parameters(), a["clip"])
    opt.step()
    return loss.item(), {k: float(parti[k]) for k in ("perc", "mod", "nuovo")}


def valuta_test(modello, tau, ris, cartella, limite_test=None):
    scrivi("Test sets evaluation:")
    risultati = {}
    for nome in TEST:
        es = carica_split(nome, ris, limite_test)
        pred, perc, giri = predici_giri(modello, ris, es, tau)
        m = inglese(misure(es, pred, perc))
        risultati[nome] = {"examples": len(es.record), **m, "turns": float(giri.float().mean())}
        scrivi(
            f"  {nome:<20} {len(es.record):>5} ex | success {m['success'] * 100:5.1f}% | "
            f"semantic {m['semantic_success'] * 100:5.1f}% | "
            f"perc {m['perception_cells'] * 100:5.2f}% cells, {m['perception_rooms'] * 100:4.1f}% rooms | "
            f"unreq {m['unrequested_per_example']:.2f}/ex | turns {risultati[nome]['turns']:.2f}"
        )
    (cartella / "test_metrics.json").write_text(json.dumps(risultati, indent=2), encoding="utf-8")
    return risultati


def addestra(conf, device, limite_train=None, limite_val=None, test=True, limite_test=None):
    inizio = time.time()
    a = conf["addestramento"]
    ris, train, modello, opt = prepara(conf, device, limite_train)
    val = carica_split("val", ris, limite_val)
    n = len(train.record)
    passi_epoca = math.ceil(n / a["batch"])
    totale = a["epoche"] * passi_epoca
    sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: fattore_lr(s, a["warmup"], totale))
    uscita = Path(conf["uscita"])
    cartella = (uscita if uscita.is_absolute() else RADICE / uscita) / f"{conf['nome']}_seed{conf['seed']}"
    cartella.mkdir(parents=True, exist_ok=True)
    (cartella / "config.yaml").write_text(yaml.safe_dump(conf, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (cartella / "groups.jsonl").write_text("", encoding="utf-8")
    gpu = f" ({torch.cuda.get_device_name(0)})" if device.startswith("cuda") else ""
    scrivi(RIGA)
    scrivi(f"LevelEdit · M1-P v2 training   run: {cartella.name}   device: {device}{gpu}")
    scrivi(f"parameters: {sum(p.numel() for p in modello.parameters()):,}   train: {n:,}   val: {len(val.record):,}")
    scrivi(
        f"batch {a['batch']}   epochs {a['epoche']}   lr {a['lr']}   dropout {conf['modello']['dropout']}   "
        f"p_completa {a.get('p_completa', 0.15)}   pixel_aug {conf['modello'].get('pixel_aug', True)}"
    )
    scrivi(RIGA)
    bf16 = bool(a["bf16"]) and device.startswith("cuda")
    migliore, attesa, tempi, riepilogo = -1.0, 0, [], {}
    with open(cartella / "metrics.csv", "w", newline="", encoding="utf-8") as f:
        scrittore = None
        for epoca in range(1, a["epoche"] + 1):
            t0 = time.time()
            modello.train()
            ordine = torch.randperm(n, generator=torch.Generator().manual_seed(conf["seed"] * 1000 + epoca))
            perdite, parti = [], {"perc": [], "mod": [], "nuovo": []}
            for i in range(0, n, a["batch"]):
                l, p = passo(modello, opt, prepara_batch(ris, train, ordine[i : i + a["batch"]]), a, bf16)
                sched.step()
                perdite.append(l)
                for k in parti:
                    parti[k].append(p[k])
            tau, mis, pred, perc, giri = valuta(modello, ris, val, conf["soglie"])
            gruppi = gruppi_inglese(val, pred, perc)
            tempi.append((time.time() - t0) / 60)
            lr = sched.get_last_lr()[0]
            turns = float(giri.float().mean())
            riga = {
                "epoch": epoca,
                "train_loss": float(np.mean(perdite)),
                "train_loss_perception": float(np.mean(parti["perc"])),
                "train_loss_change": float(np.mean(parti["mod"])),
                "train_loss_new_type": float(np.mean(parti["nuovo"])),
                "lr": lr,
                "tau": tau,
                **inglese(mis),
                "turns": turns,
                "minutes": tempi[-1],
            }
            if scrittore is None:
                scrittore = csv.DictWriter(f, fieldnames=list(riga))
                scrittore.writeheader()
            scrittore.writerow(riga)
            f.flush()
            with open(cartella / "groups.jsonl", "a", encoding="utf-8") as g:
                g.write(json.dumps({"epoch": epoca, "tau": tau, **gruppi}, ensure_ascii=False) + "\n")
            nuovo_migliore = mis["successo"] > migliore
            scrivi(
                f"Epoch {epoca:>2}/{a['epoche']} | loss {riga['train_loss']:.3f} "
                f"(p {riga['train_loss_perception']:.3f} m {riga['train_loss_change']:.3f} n {riga['train_loss_new_type']:.3f}) | "
                f"val {mis['successo'] * 100:5.1f}% (tau {tau}), sem {mis['successo_semantico'] * 100:5.1f}% | "
                f"perc {mis['perc_celle'] * 100:5.2f}% / {mis['perc_stanze'] * 100:4.1f}% | "
                f"unreq {mis['non_richieste_media']:.2f} | turns {turns:.2f} | {tempi[-1]:.2f}m"
                + ("  * best" if nuovo_migliore else "")
            )
            if nuovo_migliore:
                migliore, attesa = mis["successo"], 0
                torch.save({"state": modello.state_dict(), "tau": tau, "epoch": epoca, "conf": conf}, cartella / "best.pt")
                riepilogo = {"best_epoch": epoca, "tau": tau, "val": {**inglese(mis), "turns": turns}, "groups": gruppi}
            else:
                attesa += 1
                if attesa >= a["pazienza"]:
                    break
    ck = torch.load(cartella / "best.pt", map_location=device, weights_only=False)
    modello.load_state_dict(ck["state"])
    modello.eval()
    v = riepilogo["val"]
    scrivi(RIGA)
    scrivi(
        f"Best epoch {riepilogo['best_epoch']}   tau {riepilogo['tau']}   val {v['success'] * 100:.1f}%   "
        f"semantic {v['semantic_success'] * 100:.1f}%   perc {v['perception_cells'] * 100:.2f}% / {v['perception_rooms'] * 100:.1f}%   "
        f"unreq {v['unrequested_per_example']:.2f}   turns {v['turns']:.2f}"
    )
    for chiave in ("biome", "origin"):
        scrivi(f"  by {chiave:<6}: " + " | ".join(f"{k} {m['success'] * 100:.1f}%" for k, m in riepilogo["groups"][chiave].items()))
    riepilogo.update(
        parameters=sum(p.numel() for p in modello.parameters()),
        epochs_done=len(tempi),
        minutes_per_epoch=sum(tempi) / len(tempi),
    )
    scrivi(RIGA)
    if test:
        riepilogo["test"] = valuta_test(modello, ck["tau"], ris, cartella, limite_test)
    riepilogo["total_minutes"] = (time.time() - inizio) / 60
    (cartella / "summary.json").write_text(json.dumps(riepilogo, indent=2, ensure_ascii=False), encoding="utf-8")
    scrivi(f"Done in {riepilogo['total_minutes']:.1f} min -> {cartella}")
    return cartella


def controllo_batch(conf, device, esempi=128, passi=600):
    a = conf["addestramento"]
    ris, es, modello, opt = prepara(conf, device, esempi)
    b = prepara_batch(ris, es, torch.arange(len(es.record)))
    bf16 = bool(a["bf16"]) and device.startswith("cuda")
    modello.train()
    perdite = [passo(modello, opt, b, a, bf16)[0] for _ in range(passi)]
    pred, perc, _ = predici_giri(modello, ris, es, 0.8)
    m = misure(es, pred, perc)
    return {
        "loss_iniziale": perdite[0],
        "loss_finale": perdite[-1],
        "successo_finale": m["successo"],
        "perc_stanze": m["perc_stanze"],
    }


def main():
    ap = argparse.ArgumentParser(description="Train M1-P v2.")
    ap.add_argument("--config", default=str(RADICE / "configs" / "model_conf_m1p_v2_med.yaml"))
    ap.add_argument("--seed", type=int)
    ap.add_argument("--epoche", type=int)
    ap.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    ap.add_argument("--no-test", action="store_true")
    ap.add_argument("--controllo-batch", action="store_true")
    ap.add_argument("--passi", type=int, default=600)
    x = ap.parse_args()
    conf = carica_config(x.config)
    if x.seed is not None:
        conf["seed"] = x.seed
    if x.epoche is not None:
        conf["addestramento"]["epoche"] = x.epoche
    if x.controllo_batch:
        print(json.dumps(controllo_batch(conf, x.device, passi=x.passi), indent=2))
    else:
        addestra(conf, x.device, test=not x.no_test)


if __name__ == "__main__":
    main()
