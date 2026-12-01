import csv
import json

import pytest
import torch

from model.model import M1
from model.train import addestra, carica_config, controllo_batch, fattore_lr, ottimizzatore


def test_fattore_lr():
    assert fattore_lr(0, 1000, 18000) == 0.0 and fattore_lr(1000, 1000, 18000) == 1.0
    assert abs(fattore_lr(9500, 1000, 18000) - 0.5) < 1e-9 and fattore_lr(18000, 1000, 18000) < 1e-9


def test_gruppi_senza_weight_decay():
    m = M1()
    opt = ottimizzatore(m, 3e-4, 0.05)
    con, senza = opt.param_groups
    assert con["weight_decay"] == 0.05 and senza["weight_decay"] == 0.0
    ids_senza = {id(p) for p in senza["params"]}
    for mod in m.modules():
        if isinstance(mod, (torch.nn.LayerNorm, torch.nn.Embedding)):
            assert all(id(p) in ids_senza for p in mod.parameters())


def test_soglie_arrivano_al_punto_neutro_del_peso():
    for f in ("configs/model_conf.yaml", "configs/model_conf_segnata.yaml", "configs/model_conf_x2.yaml",
              "configs/model_conf_x2_pixel.yaml", "configs/model_conf_x2_pixel_dino.yaml"):
        c = carica_config(f)
        w = c["addestramento"]["pos_weight"]
        assert max(c["soglie"]) >= w / (w + 1)


def conf_piccola(tmp_path):
    c = carica_config("configs/model_conf.yaml")
    c["addestramento"].update(batch=16, epoche=2, warmup=2)
    c["uscita"] = str(tmp_path)
    return c


def test_run_piccolo_scrive_tutto_ed_e_riproducibile(tmp_path):
    a = addestra(conf_piccola(tmp_path / "a"), "cpu", limite_train=64, limite_val=32)
    b = addestra(conf_piccola(tmp_path / "b"), "cpu", limite_train=64, limite_val=32)
    for f in ("config.yaml", "metrics.csv", "best.pt", "summary.json"):
        assert (a / f).exists()
    assert len(list((a / "examples").glob("*.png"))) == 2

    def righe(p):
        with open(p / "metrics.csv", encoding="utf-8") as f:
            return [{k: v for k, v in r.items() if k != "minutes"} for r in csv.DictReader(f)]

    assert len(righe(a)) == 2 and righe(a) == righe(b)
    assert {"epoch", "train_loss", "tau", "success", "perception_cells", "unrequested_per_example"} <= set(righe(a)[0])


def test_misure_per_gruppo_a_ogni_epoca(tmp_path):
    p = addestra(conf_piccola(tmp_path), "cpu", limite_train=64, limite_val=32, esempi=0)
    with open(p / "groups.jsonl", encoding="utf-8") as f:
        righe = [json.loads(r) for r in f]
    assert [r["epoch"] for r in righe] == [1, 2]
    assert set(righe[0]) == {"epoch", "tau", "biome", "origin"} and righe[0]["origin"]


def test_valutazione_sul_test_solo_se_chiesta(tmp_path):
    senza = addestra(conf_piccola(tmp_path / "a"), "cpu", limite_train=32, limite_val=16, esempi=0)
    assert not (senza / "test_metrics.json").exists()
    con = addestra(conf_piccola(tmp_path / "b"), "cpu", limite_train=32, limite_val=16, esempi=0, test=True, limite_test=8)
    r = json.loads((con / "test_metrics.json").read_text(encoding="utf-8"))
    assert set(r) == {"test_main", "test_compositional", "test_length", "test_ambiguous"}
    assert all(0 <= v["success"] <= 1 and v["examples"] == 8 for v in r.values())


def test_config_x2_uguale_alla_base_tranne_immagine():
    base, x2 = carica_config("configs/model_conf.yaml"), carica_config("configs/model_conf_x2.yaml")
    assert x2.pop("scala") == 2 and x2["modello"].pop("d_celle") == 1536
    assert x2.pop("nome") == "m1_x2" and base.pop("nome") == "m1"
    assert x2 == base


def test_config_x2_pixel_uguale_alla_x2_tranne_i_pixel():
    x2, px = carica_config("configs/model_conf_x2.yaml"), carica_config("configs/model_conf_x2_pixel.yaml")
    assert px["modello"].pop("pixel") == 256 and px["modello"].pop("pixel_drop") == 0.2
    assert px.pop("nome") == "m1_x2_pixel" and x2.pop("nome") == "m1_x2"
    assert px == x2


def test_run_piccolo_pixel(tmp_path):
    c = carica_config("configs/model_conf_x2_pixel.yaml")
    c["addestramento"].update(batch=16, epoche=1, warmup=2)
    c["uscita"] = str(tmp_path)
    p = addestra(c, "cpu", limite_train=32, limite_val=16, esempi=1)
    ck = torch.load(p / "best.pt", weights_only=False)
    assert ck["state"]["celle_proj.weight"].shape == (384, 1536 + 256)
    assert any(k.startswith("pixel_enc.") for k in ck["state"])
    assert len(list((p / "examples").glob("*.png"))) == 1


def test_ottimizzatore_con_dino_sbloccato():
    m = M1(d_celle=1536, dino=2, scala=2)
    gruppi = ottimizzatore(m, 3e-4, 0.05, 2e-5).param_groups
    dino = {id(p) for p in m.dino.parameters()}
    assert len(gruppi) == 4 and sum(len(g["params"]) for g in gruppi) == len(list(m.parameters()))
    for g in gruppi[:2]:
        assert g["lr"] == 3e-4 and not any(id(p) in dino for p in g["params"])
    for g in gruppi[2:]:
        assert g["lr"] == 2e-5 and all(id(p) in dino for p in g["params"])
    assert gruppi[2]["weight_decay"] == 0.05 and all(p.ndim >= 2 for p in gruppi[2]["params"])
    assert gruppi[3]["weight_decay"] == 0.0 and all(p.ndim < 2 for p in gruppi[3]["params"])
    with pytest.raises(ValueError):
        ottimizzatore(m, 3e-4, 0.05)


def test_config_dino_uguale_alla_x2_pixel_tranne_dino():
    px, dn = carica_config("configs/model_conf_x2_pixel.yaml"), carica_config("configs/model_conf_x2_pixel_dino.yaml")
    assert dn["modello"].pop("dino") == 2 and dn["addestramento"].pop("lr_dino") == 0.00002
    assert dn.pop("nome") == "m1_x2_pixel_dino" and px.pop("nome") == "m1_x2_pixel"
    assert dn == px


def test_run_piccolo_dino(tmp_path):
    from model.dino import CodaDino
    c = carica_config("configs/model_conf_x2_pixel_dino.yaml")
    c["addestramento"].update(batch=16, epoche=1, warmup=2)
    c["uscita"] = str(tmp_path)
    p = addestra(c, "cpu", limite_train=32, limite_val=16, esempi=1)
    stato = torch.load(p / "best.pt", weights_only=False)["state"]
    iniziale = CodaDino(2, 2).state_dict()
    assert set(f"dino.{k}" for k in iniziale) <= set(stato)
    assert any(not torch.equal(stato[f"dino.{k}"], v) for k, v in iniziale.items())
    assert len(list((p / "examples").glob("*.png"))) == 1


def test_scala_e_ingresso_del_modello_devono_coincidere(tmp_path):
    c = conf_piccola(tmp_path)
    c["modello"]["d_celle"] = 1536
    with pytest.raises(ValueError):
        addestra(c, "cpu", limite_train=8, limite_val=8, esempi=0)


def test_run_piccolo_x2(tmp_path):
    c = carica_config("configs/model_conf_x2.yaml")
    c["addestramento"].update(batch=16, epoche=1, warmup=2)
    c["uscita"] = str(tmp_path)
    p = addestra(c, "cpu", limite_train=32, limite_val=16, esempi=1)
    ck = torch.load(p / "best.pt", weights_only=False)
    assert ck["state"]["celle_proj.weight"].shape == (384, 1536) and ck["conf"]["scala"] == 2
    assert len(list((p / "examples").glob("*.png"))) == 1


def test_controllo_batch_impara(tmp_path):
    r = controllo_batch(conf_piccola(tmp_path), "cpu", esempi=8, passi=60)
    assert 6 < r["loss_iniziale"] < 10 and r["loss_finale"] < r["loss_iniziale"] / 2
