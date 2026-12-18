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

    def door_sprite(self, gruppo, tipo, lato, prefisso_gioco=None):
        """Sprite interno 16x16 per porte di bordo (T/B/L/R), normalizzato e ruotato al lato richiesto."""
        key = (gruppo, tipo, lato, prefisso_gioco)
        if key not in self.door_cache:
            top = self._best_door_top(gruppo, tipo)
            if top is None and prefisso_gioco is not None:
                top = self._best_door_top(None, tipo, prefisso_gioco=prefisso_gioco)
            if top is None:
                top = self._best_door_top(None, tipo)
            self.door_cache[key] = _from_top(top, lato).copy() if top is not None else None
        return self.door_cache[key]

    def _best_door_top(self, gruppo, tipo, prefisso_gioco=None):
        key = ("_top", gruppo, tipo, prefisso_gioco)
        if key not in self.door_cache:
            conta, esempio = Counter(), {}
            if gruppo is not None:
                gruppi_iter = [self.per_gruppo.get(gruppo, [])]
            else:
                gruppi_iter = [
                    items for g, items in self.per_gruppo.items()
                    if prefisso_gioco is None or g.startswith(prefisso_gioco)
                ]
            for sorgenti in gruppi_iter:
                for k, tipi in sorgenti:
                    im = self.immagini[k]
                    for y in range(8):
                        for x in range(10):
                            if tipi[y][x] != tipo:
                                continue
                            border = _door_border(y, x)
                            if border is None:
                                continue
                            s, py0, px0 = border
                            py_nb, px_nb = (y, x + 1) if s in ("T", "B") else (y + 1, x)
                            if tipi[py_nb][px_nb] != "#W":
                                continue
                            sp = np.ascontiguousarray(_to_top(im[py0:py0 + CELLA, px0:px0 + CELLA], s))
                            b = sp.tobytes()
                            conta[b] += 1
                            if b not in esempio:
                                esempio[b] = sp
            self.door_cache[key] = esempio[conta.most_common(1)[0][0]] if conta else None
        return self.door_cache[key]


def _door_border(y, x):
    """Restituisce (lato, py0, px0) del riquadro 16x16 per una porta sul bordo, o None."""
    if y == 0 and 0 < x < 9:
        return "T", 0, x * CELLA + 8
    if y == 7 and 0 < x < 9:
        return "B", 7 * CELLA, x * CELLA + 8
    if x == 0 and 0 < y < 7:
        return "L", y * CELLA + 8, 0
    if x == 9 and 0 < y < 7:
        return "R", y * CELLA + 8, 9 * CELLA
    return None


def _to_top(sprite, lato):
    if lato == "T":
        return sprite
    if lato == "B":
        return sprite[::-1, :, :]
    if lato == "L":
        return np.rot90(sprite, -1)
    return np.rot90(sprite, 1)


def _from_top(sprite, lato):
    if lato == "T":
        return sprite
    if lato == "B":
        return sprite[::-1, :, :]
    if lato == "L":
        return np.rot90(sprite, 1)
    return np.rot90(sprite, -1)


def _is_half_shifted_door(immagine, prima, y, x, lato):
    """True se la porta occupa due mezze celle adiacenti (+8px); False se e' una porta 1x1 allineata alla cella."""
    py_nb, px_nb = (y, x + 1) if lato in ("T", "B") else (y + 1, x)
    if prima[py_nb * 10 + px_nb] != "#W":
        return False
    if prima[y * 10 + x] not in (".O", "DK"):
        return True
    p_tile = quadratino(immagine, py_nb, px_nb)
    if lato in ("T", "B"):
        for cx in range(1, 9):
            if cx in (x, px_nb):
                continue
            if prima[y * 10 + cx] == "#W" and prima[y * 10 + cx - 1] not in (".O", "DK"):
                if np.array_equal(p_tile, quadratino(immagine, y, cx)):
                    return False
    else:
        for cy in range(1, 7):
            if cy in (y, py_nb):
                continue
            if prima[cy * 10 + x] == "#W" and prima[(cy - 1) * 10 + x] not in (".O", "DK"):
                if np.array_equal(p_tile, quadratino(immagine, cy, x)):
                    return False
    return True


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


DOOR_GROUND = {".F", ".S", ".G", ".T"}


def _door_open_tile(immagine, prima, y, x, lato, shifted, gruppo, libreria):
    if lato == "T":
        inside = [(1, x), (1, x + 1)] if shifted else [(1, x)]
    elif lato == "B":
        inside = [(6, x), (6, x + 1)] if shifted else [(6, x)]
    elif lato == "L":
        inside = [(y, 1), (y + 1, 1)] if shifted else [(y, 1)]
    else:
        inside = [(y, 8), (y + 1, 8)] if shifted else [(y, 8)]
    for iy, ix in inside:
        if prima[iy * 10 + ix] in DOOR_GROUND:
            return quadratino(immagine, iy, ix)
    sorg_f = vicina(prima, ".F", y, x)
    return quadratino(immagine, *sorg_f) if sorg_f is not None else libreria.tile(gruppo, ".F")


def ridisegna(immagine, prima, dopo, gruppo, libreria):
    out = immagine.copy()
    prefisso_gioco = gruppo.split(":")[0] + ":" if ":" in gruppo else None
    for c in range(80):
        if dopo[c] == prima[c]:
            continue
        tipo = dopo[c]
        y, x = c // 10, c % 10
        if tipo in (".O", "DK"):
            border = _door_border(y, x)
            if border is not None:
                lato, shift_y, shift_x = border
                shifted = _is_half_shifted_door(immagine, prima, y, x, lato)
                py0, px0 = (shift_y, shift_x) if shifted else (y * CELLA, x * CELLA)
                if tipo == ".O":
                    fl = _door_open_tile(immagine, prima, y, x, lato, shifted, gruppo, libreria)
                    if fl is not None:
                        out[py0:py0 + CELLA, px0:px0 + CELLA] = fl
                        continue
                else:
                    sp = libreria.door_sprite(gruppo, tipo, lato, prefisso_gioco)
                    if sp is not None:
                        out[py0:py0 + CELLA, px0:px0 + CELLA] = sp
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
