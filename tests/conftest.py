from pathlib import Path

import pytest
import torch

from model.data import Risorse, carica_split
from model.train import carica_config

FEAT_X1 = Path("data/dataset/features_dinov3_s16.npy")
FEAT_X2 = Path("data/dataset/features_dinov3_s16_x2.npy")


@pytest.fixture(scope="session")
def risorse():
    if not FEAT_X1.exists():
        pytest.skip(f"Missing {FEAT_X1}")
    return Risorse.carica("cpu")


@pytest.fixture(scope="session")
def risorse_x2():
    if not FEAT_X2.exists():
        pytest.skip(f"Missing {FEAT_X2}")
    return Risorse.carica("cpu", scala=2)


@pytest.fixture(scope="session")
def val_split(risorse):
    return carica_split("val", risorse)


@pytest.fixture(scope="session")
def val_sample(risorse):
    return carica_split("val", risorse, limite=50)


@pytest.fixture
def rand_pixels():
    def _make(batch, seed=0):
        gen = torch.Generator().manual_seed(seed)
        return torch.randint(0, 256, (batch, 80, 3, 16, 16), dtype=torch.uint8, generator=gen)

    return _make


@pytest.fixture
def dummy_inputs():
    def _make(batch=2, d_cells=384, seq_len=5):
        cells = torch.randn(batch, 80, d_cells)
        text = torch.randn(batch, seq_len, 768)
        pad = torch.zeros(batch, seq_len, dtype=torch.bool)
        return cells, text, pad

    return _make


@pytest.fixture
def small_cfg():
    def _make(tmp_path, path="configs/model_conf.yaml", epochs=2, batch=16, warmup=2):
        cfg = carica_config(path)
        cfg["addestramento"].update(batch=batch, epoche=epochs, warmup=warmup)
        cfg["uscita"] = str(tmp_path)
        return cfg

    return _make
