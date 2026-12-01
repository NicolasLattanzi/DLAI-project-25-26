import torch
from torch import nn


class Blocco(nn.Module):
    def __init__(self, d, teste, mlp, dropout):
        super().__init__()
        self.ln1 = nn.LayerNorm(d)
        self.self_att = nn.MultiheadAttention(d, teste, dropout=dropout, batch_first=True)
        self.ln2 = nn.LayerNorm(d)
        self.cross_att = nn.MultiheadAttention(d, teste, dropout=dropout, batch_first=True)
        self.ln3 = nn.LayerNorm(d)
        self.mlp = nn.Sequential(nn.Linear(d, mlp), nn.GELU(), nn.Dropout(dropout), nn.Linear(mlp, d))

    def forward(self, x, t, pad):
        a = self.ln1(x)
        x = x + self.self_att(a, a, a, need_weights=False)[0]
        a = self.ln2(x)
        x = x + self.cross_att(a, t, t, key_padding_mask=pad, need_weights=False)[0]
        return x + self.mlp(self.ln3(x))


class M1(nn.Module):
    def __init__(self, d=384, blocchi=6, teste=6, mlp=1536, dropout=0.1, tipi=29, d_celle=384, d_testo=768, bozza=False,
                 pixel=0, pixel_drop=0.0, dino=0, scala=1):
        super().__init__()
        self.d_celle = d_celle
        self.pixel_drop = pixel_drop
        self.pixel_enc = nn.Sequential(
            nn.Conv2d(3, 32, 3, padding=1), nn.GELU(),
            nn.Conv2d(32, 64, 3, stride=2, padding=1), nn.GELU(),
            nn.Conv2d(64, 128, 3, stride=2, padding=1), nn.GELU(),
            nn.Flatten(), nn.Linear(128 * 4 * 4, pixel)) if pixel else None
        self.celle_ln = nn.LayerNorm(d_celle + pixel)
        self.celle_proj = nn.Linear(d_celle + pixel, d)
        self.riga = nn.Embedding(8, d)
        self.colonna = nn.Embedding(10, d)
        self.testo_proj = nn.Linear(d_testo, d)
        self.bozza = nn.Embedding(tipi + 1, d) if bozza else None
        self.blocchi = nn.ModuleList(Blocco(d, teste, mlp, dropout) for _ in range(blocchi))
        self.ln_fin = nn.LayerNorm(d)
        self.percezione = nn.Linear(d, tipi)
        self.modifica = nn.Linear(d, 1)
        self.nuovo = nn.Linear(d, tipi)
        self.dino = None
        self.forma_ingresso = (80, d_celle)
        if dino:
            from model.dino import CodaDino
            self.dino = CodaDino(dino, scala)
            if d_celle != self.dino.d * scala * scala:
                raise ValueError(f"con DINOv3 sbloccato e scala {scala} d_celle deve essere {self.dino.d * scala * scala}, non {d_celle}")
            self.forma_ingresso = (self.dino.prefisso + 80 * scala * scala, self.dino.d)

    def forward(self, celle, testo, pad, bozza=None, pixel=None):
        if self.dino is not None:
            celle = self.dino(celle)
        if self.pixel_enc is not None:
            b, n = pixel.shape[:2]
            v = self.pixel_enc(pixel.reshape(b * n, 3, 16, 16).float() / 255).reshape(b, n, -1)
            if self.training and self.pixel_drop > 0:
                v = v * (torch.rand(b, n, 1, device=v.device) >= self.pixel_drop)
            celle = torch.cat([celle, v.to(celle.dtype)], -1)
        k = torch.arange(celle.shape[1], device=celle.device)
        x = self.celle_proj(self.celle_ln(celle)) + self.riga(k // 10) + self.colonna(k % 10)
        if bozza is not None:
            x = x + self.bozza(bozza)
        t = self.testo_proj(testo)
        for b in self.blocchi:
            x = b(x, t, pad)
        x = self.ln_fin(x)
        return self.percezione(x), self.modifica(x).squeeze(-1), self.nuovo(x)


def da_config(conf):
    return M1(**conf["modello"], scala=conf.get("scala", 1))
