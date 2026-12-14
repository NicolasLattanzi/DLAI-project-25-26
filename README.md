# LevelEdit - Deep Learning & AI project

Deep Learning & AI  course project, Sapienza University of Rome.

In this repository we present a project whose basic idea is to find out whether a model can change the layout of a 2D video-game environment starting from a given instruction.

We used two games to build the dataset: *The Legend of Zelda* and *The Legend of Zelda: Link's Awakening*.

The model receives an English instruction and a visual representation of the room (160×128 RGB) in the form of DINOv3 vectors (one for each of the 80 patches of 16×16 pixels, 384 dimensions each). From these visual embeddings it must recognise / reconstruct the symbolic encoding of the tiles and apply the requested edit to the grid (8 rows × 10 columns).

 ![results when using instruction "Remove all the enemies"](https://github.com/NicolasLattanzi/DLAI-project-25-26/blob/main/esempio_nemici.jpg?raw=true) 

This is an example with the instruction "remove all enemies"

[TRY THE DEMO!](https://nicolaslattanzi.github.io/DLAI-project-25-26/)

**Dataset composition:** 5,485 rooms in total (`rooms.jsonl` and `images.npz`): 978 real rooms from *Link's Awakening* and *Zelda 1* (686 train, 99 validation, 193 test; they come from 999 usable roomss) plus 4,507 rooms generated from the real training rooms (train only). On top of these rooms, the dataset provides **241,863 instruction-edit examples** (**121,343** unique English instructions): **236,628** training examples (`dataset_train.jsonl.gz`, combining template instructions, Qwen2.5-7B-Instruct and Gemma 4 26B-A4B paraphrases, and 30,000 Free-Edit examples covering all 28 usable tile types, extended counts up to 8, geometric shapes, swaps, relative shifts, exceptions, and no-ops), **976** validation examples, and **4,259** held-out test examples (`1,837` main, `842` compositional, `665` length, `915` ambiguous).

---

## 1. The task

The model must

1. **execute** what the instruction asks, and
2. **preserve** everything else.

A prediction counts as a **full success** only if both hold. Every result is checked by a program: each instruction is generated together with a verifier, so the evaluation is exact. At the moment we don't count playability of the edited room as an hard requirement, but it is used as a criterion to rank alternative solutions.

```
screenshot (160x128) ──► DINOv3 (frozen) ─┐
                                          ├─► M1 ──► 8x10 grid of two-symbol codes ──► re-drawn room
instruction (English) ─► Flan-T5 (frozen) ┘
```

## 2. World representation

- **Grid:** one screen = 8 rows × 10 columns, each cell 16×16 px (image 160×128). Coordinates are (row, column), (0, 0) top-left.
- **Classes (11):** out of map, wall, floor, water/hazard, bridge, locked door, key, block, stairs, player, enemy.
- **Types (~30):** what is exactly in a cell (hole, lava, pot, bush, pillar, pushable block, tall grass, shallow water, …). The model predicts types.
- **Two-symbol code = class + type**, e.g. `#W` wall, `#P` pillar, `BP` pushable block, `.G` tall grass, `.S` shallow water, `~H` hole, `.O` doorway.
- Link is deleted from images and instructions since it is the player that controls him. Enemies are all put in a single class (`M`) and are drawn using the sprites of the three most frequent enemies (Moblin, Gel, Spark).

## 3. Dataset

### 3.1 Real rooms

All real rooms are extracted automatically from the games via screenshots. There are 999 usable rooms:

| Biome | Link's Awakening | Zelda 1 | Total |
| --- | --- | --- | --- |
| Outdoors | 238 | 219 | 457 |
| Dungeon | 210 | 168 | 378 |
| Caves | 101 | 2 | 103 |
| Houses and interiors | 56 | 5 | 61 |
| **Total** | **605** | **394** | **999** |

*Zelda 1* rooms come from [LADX-Zelda1](https://github.com/daid/LADX-Zelda1) (Zelda 1 running in the Link's Awakening engine), so both games share the same tile format and extraction pipeline.

**Split (fixed in `split.json` before any experiment):** about 70 / 10 / 20 %, stratified by biome and game, with copies kept on the same side. Result: **686 train / 99 validation / 193 test** (21 were dropped as identical images). 

### 3.2 Generated rooms

Real rooms are not enough to train a model, so we also made new rooms from the real training rooms. We cut rooms into quarters (4×5 cells) or halves and glue together pieces from rooms that look alike. We only pick pieces that fit well together, meaning that every pair of neighbouring cells along the cut already appears somewhere in the game. Each cell is then drawn with a real 16×16 tile cut out of a real screenshot, so generated rooms look just like real ones.

To avoid cheating, we never use pieces from validation or test rooms, and no generated room is closer than 16 cells to one of them. We also remove duplicates and near-duplicates. To keep things balanced, we set how many rooms to make for each biome. When we fix a bad seam or add an object, we pick rare tile types more often than common ones (`p(i) ∝ (N / (n_i + 1))^α`, where `n_i` is how often type `i` already appears and `α` sets how strong this preference is).

As a quick check, one person looked at 50 generated rooms of each kind without knowing which was which: 46/50 of the quarter-based rooms and 45/50 of the half-based rooms looked believable. For real rooms it was 19/20.

### 3.3 Instructions

An instruction is a small **program** composed by an *operation*, a *selector* (which objects) and a *destination* (where). For every room the generator computes **all** correct "after" rooms (up to 80 are stored; records with more carry a `solutions_truncated` flag) and the sentence is produced from templates with synonyms.

| Family | Examples |
| --- | --- |
| Add | *Add a pot next to the chest*, *Put a pillar in the top-left corner* |
| Remove | *Remove the pots*, *Remove the block nearest to the door* |
| Move | *Move the pot to the left of the stairs* |
| Replace | *Turn the water into lava*, *Replace a bush with a pot* |
| Doors | *Lock the left doorway*, *Remove the locked door* |
| Zones and shapes | *Fill the pit*, *Dig a 2x2 pit in the middle*, *Add a bridge over the water* |
| Quantity | *Add three pots along the top wall*, *Remove two of the bushes* |
| Compound | *Remove the block and add a pot next to the stairs* |

- **Spatial relations:** left of / right of / above / below, next to, nearest to X, room corners and parts (*top-left corner*, *in the middle*), along a wall.
- **The noun decides the number:** *the pot* (that one), *a pot* / *one of the pots* (any, several valid answers), *the pots* / *all the pots* (all of them), *two pots* (any two).
- **Several correct answers.** Ambiguity comes from *which* object and from *where*, for this reason, any stored solution is accepted at evaluation time.
- **Language:** 70 % of training instructions are template-based; 30 % are paraphrased by Qwen2.5-7B-Instruct (a paraphrase that does not pass the meaning check falls back to the template).
- **Length:** training instructions have 1 or 2 parts (*and* / *then*); 3-part instructions appear only in the length test.

### 3.4 Test sets

All test sets use only **real** test rooms; they differ in the type of instruction.

| File | What it tests |
| --- | --- |
| `dataset_test_main.jsonl` | standard instructions, reported per biome and per game |
| `dataset_test_compositional.jsonl` | family × relation combinations never seen in training (*add … near X*, *move … to a room corner*, *remove the … nearest to X*) |
| `dataset_test_length.jsonl` | compound instructions with 3 parts |
| `dataset_test_ambiguous.jsonl` | instructions with several valid solutions |

### 3.5 Evaluation protocol

A prediction is correct if it is one of the record's `solutions`; for records with `solutions_truncated`, it is also correct if it passes the verifier and every new cell is plausible (`leveledit.evaluate.is_correct`). Besides the full success rate we report perception accuracy (cells and rooms recognised correctly), unrequested changes per example, correct type on changed cells, and results per biome and per game.


## 4. Models

### 4.1 Model 1.0 

Our first model decides all 80 cells at once.

- **Visual input:** DINOv3 ViT-S/16, frozen. The official configuration upsamples the image 2× (nearest) and concatenates the 4 patch vectors of each cell (1,536 numbers), followed by LayerNorm + linear → 384.
- **Pixel encoder:** a small CNN (3 conv layers + linear) on the 16×16 pixels of each cell alone (no context), concatenated to the DINOv3 vector. During training the pixel vector is zeroed for 20 % of the cells so the model keeps relying on DINOv3 for unseen graphics.
- **Text input:** Flan-T5-base, frozen.
- **Body:** 6 transformer blocks (d = 384, 6 heads); each block has self-attention over the 80 cells and cross-attention over the instruction tokens. ≈15.8 M trainable parameters.
- **Three heads per cell:** *perception* (type of the cell before the edit), *edit* (does the cell change, yes/no), *new type* (what it becomes). The output grid is the perceived grid, with changed cells replaced by the new type when the edit probability exceeds a threshold τ.
- **Loss for multiple solutions ("closest valid solution"):** the edit and new-type losses are computed against each stored solution and only the smallest is back-propagated. This avoids punishing correct answers when the arbitrary first solution is not the one the model chose. The edit head uses weight 33 on positives; τ is chosen on validation.
- **Training:** AdamW, lr 3e-4, batch 128, 40 epochs, best epoch and τ selected on validation full success; about 12 minutes per run on one RTX 4090.

### 4.2 Results (validation, 976 examples)

da scrivere

### 4.3 Model 2.0

1.0 decides every cell on its own, so when an instruction has several correct answers (*"add a pot next to the chest"* can be done in 3 places), different cells may pick different answers. The result is a mix of two solutions, or only half of one.

2.0 is the same network as 1.0 with one extra input, the **draft**: the edits we have already decided on, with a special value for cells where nothing is decided yet. It works in rounds. It starts with an empty draft, which is exactly 1.0. In each round it picks **one** edit, the cell with the highest edit probability (if it is above τ) together with the new type predicted for it, and adds it to the draft. Then it recomputes everything, and a cell already in the draft is never picked again. It stops when no cell is above τ, or after a maximum number of rounds.


## 5. Quick start

Requirements: your own legally obtained copy of *The Legend of Zelda: Link's Awakening DX* (U) v1.0 (see SHA-1 below), access to the gated DINOv3 weights on Hugging Face, and a GPU (we used an RTX 4090 24 GB).

```bash
# 1. Extract rooms from the ROM (checks the ROM SHA-1 at every start)
#    code in src/la_extract/ (entry point: extract_rooms.py)

# 2. Compute frozen features (once)
python -m leveledit.features --upscale 2        # DINOv3 vectors, 2x
python -m flan_t5.text_features                 # Flan-T5 vectors of every sentence

# 3. Train the official 1.0 (validation only)
python -m model.train --config configs/model_conf_x2_pixel.yaml

# 4. Final evaluation on the four test sets: use only for final results
python -m model.train --config configs/model_conf_x2_pixel.yaml --test

# 5. Look at one example: grids before/after + three-panel image
python -m model.demo --esempio 22 --frase "Add a pit next to the stairs"
```

Each run writes `best.pt`, `metrics.csv`, `groups.jsonl` (results per biome and per game), `summary.json` and, with `--test`, `test_metrics.json` into `runs/`. Runs are reproducible with the same seed (except the variant with unfrozen DINOv3, whose attention is not deterministic on GPU).

## 6. Repository layout

```
configs/        model configurations (model_conf_x2_pixel.yaml is the official M1)
data/dataset/   dataset files (see 3.6)
src/la_extract/ room extraction from the ROM
src/leveledit/  dataset code: grids, instructions, verifier, generator, features, evaluation
src/model/      M1 / M1-P: data, model, loss, evaluate, train, demo, render
src/flan_t5/    text features
tests/          unit tests
docs/           design documents
third_party/    LADXR, LADX-Zelda1, LADX-Hackers-Toolbox, LADX-Disassembly
```

## 7. Sources and licenses

| Source | Version |
| --- | --- |
| *Link's Awakening DX* (U) v1.0 (GBC) ROM | SHA-1 `d90ac17e9bf17b6c61624ad9f05447bdb5efc01a` (verified at every start by `extract_rooms.py`) |
| [LADXR](https://github.com/daid/LADXR) | commit `4325207e` |
| [LADX-Zelda1](https://github.com/daid/LADX-Zelda1) (daid) | commit `4854999` |
| [LADX-Hackers-Toolbox](https://github.com/daid/LADX-Hackers-Toolbox) (daid) | commit `78b5d64` |
| [LADX-Disassembly](https://github.com/zladx/LADX-Disassembly) (ZLADX) | commit `2a5c2c0d` |
| Qwen/Qwen2.5-7B-Instruct (instruction paraphrases) | Apache-2.0 license |
| `google/flan-t5-base` (text encoder) | revision `7bcac572`, Apache-2.0 license |
| `facebook/dinov3-vits16-pretrain-lvd1689m` (visual encoder) | revision `114c1379950215c8b35dfcd4e90a5c251dde0d32`, Meta DINOv3 license, *gated* repo (manual access) |

**Legal note.** This is a non-commercial academic project. No ROM is distributed with this repository and you must provide your own copy. *The Legend of Zelda* and *Link's Awakening* graphics and data belong to Nintendo; the game-derived data used here is for private research and study only.
