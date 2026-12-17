import json
from collections import Counter, defaultdict

import numpy as np

from model.data import DATI

CELLA = 16
COLORI = {"#": (90, 90, 90), "~": (40, 90, 200), ".": (120, 170, 90), "=": (150, 110, 60), "D": (160, 90, 30),
          "B": (140, 100, 50), "E": (200, 200, 60), "K": (230, 200, 30), "M": (200, 40, 40), "_": (0, 0, 0)}
REGIONI = {".F", ".G", ".S", ".T", "~W", "~L", "~H", "=B"}
OVERLAY = {"MM", "KK", "BV", "BU", "BC", "BP", "#P", "#S", "#F", "#X", "#R"}


def quadratino(img, y, x):
    return img[y * CELLA:(y + 1) * CELLA, x * CELLA:(x + 1) * CELLA]


class Libreria:
    def __init__(self, immagini, stanze):
        self.immagini = immagini
        self.per_gruppo = defaultdict(list)
        self.cache = {}
        self.fallback_cache = {}
        self.door_cache = {}
        for k, r in enumerate(stanze):
            if r["split"] == "train":
                self.per_gruppo[r["gfx_group"]].append((k, r["types"]))

    @classmethod
    def carica(cls):
        z = np.load(DATI / "images.npz")
        stanze = {}
        with open(DATI / "rooms.jsonl", encoding="utf-8") as f:
            for riga in f:
                r = json.loads(riga)
                stanze[r["id"]] = r
        return cls(z["images"], [stanze[str(i)] for i in z["ids"]])

    def tile(self, gruppo, tipo):
        if (gruppo, tipo) not in self.cache:
            conta, esempio = Counter(), {}
            for k, tipi in self.per_gruppo.get(gruppo, []):
                for y in range(8):
                    for x in range(10):
                        if tipi[y][x] == tipo:
                            p = quadratino(self.immagini[k], y, x)
                            conta[p.tobytes()] += 1
                            esempio[p.tobytes()] = p
            self.cache[(gruppo, tipo)] = esempio[conta.most_common(1)[0][0]].copy() if conta else None
        return self.cache[(gruppo, tipo)]

    def tile_globale(self, prefisso_gioco, tipo):
        """Fallback sprite dallo stesso gioco o da qualunque gruppo gfx in train."""
        key = (prefisso_gioco, tipo)
        if key not in self.fallback_cache:
            conta, esempio = Counter(), {}
            for g, items in self.per_gruppo.items():
                if prefisso_gioco is not None and not g.startswith(prefisso_gioco):
                    continue
                for k, tipi in items:
                    for y in range(8):
                        for x in range(10):
                            if tipi[y][x] == tipo:
                                p = quadratino(self.immagini[k], y, x)
                                b = p.tobytes()
                                conta[b] += 1
                                if b not in esempio:
                                    esempio[b] = p
            self.fallback_cache[key] = esempio[conta.most_common(1)[0][0]].copy() if conta else None
        return self.fallback_cache[key]

    def door_pair(self, gruppo, tipo, lato):
        """Coppia (tile0, tile1) per porte .O/DK centrate sui 4 bordi (T/B/L/R), con flip speculare se manca."""
        key = (gruppo, tipo, lato)
        if key not in self.door_cache:
            opp = {"L": "R", "R": "L", "T": "B", "B": "T"}[lato]
            per_lato = {lato: Counter(), opp: Counter()}
            esempio = {}
            sorgenti = self.per_gruppo.get(gruppo, [])
            for k, tipi in sorgenti:
                im = self.immagini[k]
                for y in range(8):
                    for x in range(10):
                        if tipi[y][x] != tipo:
                            continue
                        slot = _door_slot(y, x)
                        if slot is None or slot[0] not in per_lato:
                            continue
                        s, (y0, x0), (y1, x1) = slot
                        p0, p1 = quadratino(im, y0, x0), quadratino(im, y1, x1)
                        b = (p0.tobytes(), p1.tobytes())
                        per_lato[s][b] += 1
                        if b not in esempio:
                            esempio[b] = (p0.copy(), p1.copy())
            if per_lato[lato]:
                self.door_cache[key] = esempio[per_lato[lato].most_common(1)[0][0]]
            elif per_lato[opp]:
                a, b = esempio[per_lato[opp].most_common(1)[0][0]]
                if opp in ("L", "R"):
                    self.door_cache[key] = (a[:, ::-1, :].copy(), b[:, ::-1, :].copy())
                else:
                    self.door_cache[key] = (a[::-1, :, :].copy(), b[::-1, :, :].copy())
            else:
                self.door_cache[key] = None
        return self.door_cache[key]


def _door_center_px(y, x):
    if y == 0 and x in (4, 5):
        return 0, 72
    if y == 7 and x in (4, 5):
        return 112, 72
    if x == 0 and y in (3, 4):
        return 56, 0
    if x == 9 and y in (3, 4):
        return 56, 144
    return None


def _door_slot(y, x):
    if y == 0 and x in (4, 5):
        return "T", (0, 4), (0, 5)
    if y == 7 and x in (4, 5):
        return "B", (7, 4), (7, 5)
    if x == 0 and y in (3, 4):
        return "L", (3, 0), (4, 0)
    if x == 9 and y in (3, 4):
        return "R", (3, 9), (4, 9)
    return None


def vicina(prima, tipo, y, x):
    celle = [(c // 10, c % 10) for c in range(80) if prima[c] == tipo]
    return min(celle, key=lambda p: (p[0] - y) ** 2 + (p[1] - x) ** 2) if celle else None


def _sistema_sfondi_overlay(immagine, out, prima, dopo):
    """Aggiorna lo sfondo di entita'/oggetti invariati quando il terreno adiacente cambia."""
    for c in range(80):
        if dopo[c] != prima[c] or prima[c] not in OVERLAY:
            continue
        y, x = c // 10, c % 10
        vicini = []
        if y > 0: vicini.append(c - 10)
        if y < 7: vicini.append(c + 10)
        if x > 0: vicini.append(c - 1)
        if x < 9: vicini.append(c + 1)
        cambiati = [k for k in vicini if prima[k] != dopo[k] and prima[k] in REGIONI and dopo[k] in REGIONI]
        if not cambiati:
            continue

        vecchi_colori = set()
        conta = Counter()
        migliore, max_c = cambiati[0], 0
        for k in cambiati:
            tile_old = quadratino(immagine, k // 10, k % 10).reshape(-1, 3)
            vecchi_colori.update(map(tuple, tile_old.tolist()))
            conta[dopo[k]] += 1
            if conta[dopo[k]] > max_c:
                max_c, migliore = conta[dopo[k]], k

        cella_img = quadratino(immagine, y, x)
        vis = np.zeros((CELLA, CELLA), dtype=bool)
        coda = []

        def prova(py, px):
            if vis[py, px]:
                return
            if tuple(cella_img[py, px].tolist()) not in vecchi_colori:
                return
            vis[py, px] = True
            coda.append((py, px))

        for p in range(CELLA):
            prova(0, p); prova(CELLA - 1, p); prova(p, 0); prova(p, CELLA - 1)
        head = 0
        while head < len(coda):
            py, px = coda[head]
            head += 1
            if py > 0: prova(py - 1, px)
            if py < CELLA - 1: prova(py + 1, px)
            if px > 0: prova(py, px - 1)
            if px < CELLA - 1: prova(py, px + 1)

        if coda:
            nuovo_tile = quadratino(out, migliore // 10, migliore % 10)
            dest = quadratino(out, y, x)
            dest[vis] = nuovo_tile[vis]


def ridisegna(immagine, prima, dopo, gruppo, libreria):
    out = immagine.copy()
    prefisso_gioco = gruppo.split(":")[0] + ":" if ":" in gruppo else None
    for c in range(80):
        if dopo[c] == prima[c]:
            continue
        tipo = dopo[c]
        y, x = c // 10, c % 10
        if tipo == ".O":
            px_pos = _door_center_px(y, x)
            if px_pos is not None:
                sorg_f = vicina(prima, ".F", y, x)
                fl = quadratino(immagine, *sorg_f) if sorg_f is not None else libreria.tile(gruppo, ".F")
                if fl is not None:
                    py0, px0 = px_pos
                    out[py0:py0 + CELLA, px0:px0 + CELLA] = fl
                    continue
        if tipo == "DK":
            slot = _door_slot(y, x)
            if slot is not None:
                lato, (y0, x0), (y1, x1) = slot
                pair = libreria.door_pair(gruppo, tipo, lato)
                if pair is not None:
                    out[y0 * CELLA:(y0 + 1) * CELLA, x0 * CELLA:(x0 + 1) * CELLA] = pair[0]
                    p_cell = (y1 * 10 + x1) if (y, x) == (y0, x0) else (y0 * 10 + x0)
                    if (dopo[p_cell] == prima[p_cell] and prima[p_cell] == "#W") or (y, x) == (y1, x1):
                        out[y1 * CELLA:(y1 + 1) * CELLA, x1 * CELLA:(x1 + 1) * CELLA] = pair[1]
                    continue
        sorgente = vicina(prima, tipo, y, x)
        if sorgente is not None:
            nuovo = quadratino(immagine, *sorgente)
        else:
            nuovo = libreria.tile(gruppo, tipo)
            if nuovo is None and prefisso_gioco is not None:
                nuovo = libreria.tile_globale(prefisso_gioco, tipo)
            if nuovo is None:
                nuovo = libreria.tile_globale(None, tipo)
            if nuovo is None:
                nuovo = np.empty((CELLA, CELLA, 3), np.uint8)
                nuovo[:] = COLORI.get(tipo[0], (255, 0, 255))
        out[y * CELLA:(y + 1) * CELLA, x * CELLA:(x + 1) * CELLA] = nuovo
    _sistema_sfondi_overlay(immagine, out, prima, dopo)
    return out
