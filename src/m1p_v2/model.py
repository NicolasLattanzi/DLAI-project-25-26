import torch
import torch.nn.functional as F
from torch import nn

from m1p_v2.data import NIENTE


def _indici_relativi_2d(righe=8, colonne=10):
    coords = torch.stack(
        torch.meshgrid(torch.arange(righe), torch.arange(colonne), indexing="ij"), dim=-1
    ).reshape(-1, 2)
    diff = coords[:, None, :] - coords[None, :, :]
    dy = diff[:, :, 0] + (righe - 1)
    dx = diff[:, :, 1] + (colonne - 1)
    return dy * (2 * colonne - 1) + dx


class RelSelfAttention2D(nn.Module):
    def __init__(self, d, teste, dropout, righe=8, colonne=10):
        super().__init__()
        assert d % teste == 0
        self.teste = teste
        self.d_testa = d // teste
        self.dropout = dropout
        self.qkv = nn.Linear(d, 3 * d)
        self.out = nn.Linear(d, d)
        self.resid_drop = nn.Dropout(dropout)
        self.rel_bias = nn.Embedding((2 * righe - 1) * (2 * colonne - 1), teste)
        nn.init.zeros_(self.rel_bias.weight)
        self.register_buffer("rel_index", _indici_relativi_2d(righe, colonne), persistent=False)

    def forward(self, x):
        b, n, d = x.shape
        q, k, v = self.qkv(x).chunk(3, dim=-1)
        q = q.view(b, n, self.teste, self.d_testa).transpose(1, 2)
        k = k.view(b, n, self.teste, self.d_testa).transpose(1, 2)
        v = v.view(b, n, self.teste, self.d_testa).transpose(1, 2)
        bias = self.rel_bias(self.rel_index).permute(2, 0, 1).unsqueeze(0).to(q.dtype)
        y = F.scaled_dot_product_attention(
            q, k, v, attn_mask=bias, dropout_p=self.dropout if self.training else 0.0
        )
        y = y.transpose(1, 2).contiguous().view(b, n, d)
        return self.resid_drop(self.out(y))


class Blocco2D(nn.Module):
    def __init__(self, d, teste, mlp, dropout):
        super().__init__()
        self.ln1 = nn.LayerNorm(d)
        self.self_att = RelSelfAttention2D(d, teste, dropout)
        self.ln2 = nn.LayerNorm(d)
        self.cross_att = nn.MultiheadAttention(d, teste, dropout=dropout, batch_first=True)
        self.cross_drop = nn.Dropout(dropout)
        self.ln3 = nn.LayerNorm(d)
        self.mlp = nn.Sequential(
            nn.Linear(d, mlp),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(mlp, d),
            nn.Dropout(dropout),
        )

    def forward(self, x, t, pad):
        x = x + self.self_att(self.ln1(x))
        a = self.ln2(x)
        x = x + self.cross_drop(self.cross_att(a, t, t, key_padding_mask=pad, need_weights=False)[0])
        return x + self.mlp(self.ln3(x))


class M1Pv2(nn.Module):
    """M1-P migliorato: percezione visiva per-cella disaccoppiata + ingresso simbolico + 2D RelPosBias."""

    def __init__(
        self,
        d=384,
        blocchi=6,
        teste=6,
        mlp=1536,
        dropout=0.15,
        tipi=29,
        d_celle=1536,
        d_testo=768,
        pixel=256,
        pixel_drop=0.2,
        pixel_aug=True,
        bozza=True,
    ):
        super().__init__()
        self.d_celle = d_celle
        self.pixel_drop = pixel_drop
        self.pixel_aug = pixel_aug
        self.forma_ingresso = (80, d_celle)

        # Stadio 1: percezione visiva per-cella (nessun contatto con testo o blocchi Transformer)
        self.pixel_enc = nn.Sequential(
            nn.Conv2d(3, 32, 3, padding=1),
            nn.GELU(),
            nn.Conv2d(32, 64, 3, stride=2, padding=1),
            nn.GELU(),
            nn.Conv2d(64, 128, 3, stride=2, padding=1),
            nn.GELU(),
            nn.Flatten(),
            nn.Linear(128 * 4 * 4, pixel),
        )
        self.perc_dino_ln = nn.LayerNorm(d_celle)
        self.perc_px_ln = nn.LayerNorm(pixel)
        self.perc_head = nn.Sequential(
            nn.Linear(d_celle + pixel, d),
            nn.LayerNorm(d),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(d, tipi),
        )

        # Stadio 2: Transformer 2D-aware alimentato da probabilita' simboliche (detached) + contesto DINOv3
        self.sym_proj = nn.Sequential(nn.Linear(tipi, d), nn.LayerNorm(d))
        self.edit_dino_proj = nn.Sequential(nn.LayerNorm(d_celle), nn.Linear(d_celle, d), nn.LayerNorm(d))
        self.riga = nn.Embedding(8, d)
        self.colonna = nn.Embedding(10, d)
        self.bozza = nn.Embedding(tipi + 1, d) if bozza else None
        self.passo_emb = nn.Embedding(16, d) if bozza else None
        if bozza:
            nn.init.zeros_(self.bozza.weight)
            nn.init.zeros_(self.passo_emb.weight)

        self.testo_ln = nn.LayerNorm(d_testo)
        self.testo_proj = nn.Linear(d_testo, d)
        self.blocchi = nn.ModuleList(Blocco2D(d, teste, mlp, dropout) for _ in range(blocchi))
        self.ln_fin = nn.LayerNorm(d)
        self.modifica = nn.Linear(d, 1)
        self.nuovo = nn.Linear(d, tipi)

    def _prepara_pixel(self, pixel):
        x = pixel.float() / 255.0
        if self.training and self.pixel_aug:
            b = x.shape[0]
            dev = x.device
            attivo = (torch.rand(b, 1, 1, 1, 1, device=dev) < 0.5).float()
            scala = 1.0 + attivo * (torch.rand(b, 1, 1, 1, 1, device=dev) * 0.16 - 0.08)
            sposta = attivo * (torch.rand(b, 1, 1, 1, 1, device=dev) * 0.08 - 0.04)
            rumore = torch.randn_like(x) * 0.02
            x = (x * scala + sposta + rumore).clamp(0.0, 1.0)
        return x

    def percepisci(self, celle, pixel):
        b, n = pixel.shape[:2]
        x_px = self._prepara_pixel(pixel).reshape(b * n, 3, 16, 16)
        v_px = self.pixel_enc(x_px).reshape(b, n, -1)
        v_px = self.perc_px_ln(v_px.to(celle.dtype))
        if self.training and self.pixel_drop > 0:
            maschera = (torch.rand(b, n, 1, device=v_px.device) >= self.pixel_drop).to(v_px.dtype)
            v_px = v_px * maschera
        v_dino = self.perc_dino_ln(celle)
        return self.perc_head(torch.cat([v_dino, v_px], dim=-1))

    def modifica_da_stato(self, celle, perc_logits, testo, pad, bozza=None):
        probs = F.softmax(perc_logits.detach().float(), dim=-1).to(celle.dtype)
        k = torch.arange(celle.shape[1], device=celle.device)
        x = self.sym_proj(probs) + self.edit_dino_proj(celle) + self.riga(k // 10) + self.colonna(k % 10)
        if bozza is not None and self.bozza is not None:
            x = x + self.bozza(bozza)
            n_fissate = (bozza != NIENTE).sum(dim=1).clamp(max=15)
            x = x + self.passo_emb(n_fissate)[:, None, :]
        t = self.testo_proj(self.testo_ln(testo))
        for blocco in self.blocchi:
            x = blocco(x, t, pad)
        x = self.ln_fin(x)
        return self.modifica(x).squeeze(-1), self.nuovo(x)

    def forward(self, celle, testo, pad, bozza=None, pixel=None):
        perc_logits = self.percepisci(celle, pixel)
        mod_logits, nuovo_logits = self.modifica_da_stato(celle, perc_logits, testo, pad, bozza=bozza)
        return perc_logits, mod_logits, nuovo_logits


def da_config(conf):
    return M1Pv2(**conf["modello"])
