# Local phrase model: training

An experiment outside the ChipLoom core. Nothing here is needed to compose, and the core never imports it. It
adapts a small text model (SmolLM3-3B, Apache 2.0) to ChipLoom phrase text with LoRA, on the owner's machine, and
measures what that brings. Weights and datasets stay on that machine and never enter the repository.

## Set up

A CUDA card, about 10 GB of disk (PyTorch about 3 GB, the base model 6.2 GB) and Python 3.12 or later:

```sh
python -m venv .venv-train          # or: uv venv .venv-train
uv pip install --python .venv-train/Scripts/python.exe --index-url https://download.pytorch.org/whl/cu130 "torch==2.14.1+cu130"
uv pip install --python .venv-train/Scripts/python.exe -r training/requirements.txt
.venv-train/Scripts/hf.exe download HuggingFaceTB/SmolLM3-3B-Base --revision d78a42f79198603e614095753484a04c10c2b940 --include "*.json" --include "*.safetensors" --exclude "onnx/*" --local-dir exports/model/base/SmolLM3-3B-Base
```

The scripts read the model from its folder, do not contact the Hub while they work, and keep the Hub's compiled
kernels off (`HF_HUB_OFFLINE`, `USE_HUB_KERNELS`; set either yourself to override). On a 24 GB card gradient
checkpointing must stay on for batches of 4,096 tokens and more; without it the run stops with a clear message
instead of crawling (the scripts cap their video memory to what is free). The model needs about 14 GiB, but PyTorch
keeps everything it touched: `--memory 15` holds a run to 15 GiB, so the machine stays usable meanwhile. A cap that is
too low stops the run on its largest batch (the state is saved): the largest batches of a 74,000-example dataset needed
14.9 GiB, so that run stopped under `--memory 15` and went on under `--memory 18`.

## Use

1. `chiploom dataset build MODULES --output exports/dataset-name` turns modules you own into examples
   (`docs/CLI.md`, "Phrase model data").
2. `training/tokens.py DATASET --model BASE` counts the real tokens of the examples.
3. `training/train.py DATASET --model BASE --output RUN --steps N` trains the adapter; `--scratch` trains a small
   Transformer from nothing on the same data as a control. `log.jsonl` and `summary.json` hold the speed and the losses.
   A run longer than a night is described below.
4. `training/evaluate.py DATASET --model BASE --adapter RUN/adapter --scratch RUN2/scratch` compares them on songs the
   training never saw.
5. `training/sample.py` asks a model to write one channel of held-out windows and checks the format of its answers.
6. `training/write.py` lets a model write a short song from nothing into a validated project.
7. `training/plan_reserve.py MODULES --output PLANS.jsonl` reads the plan of each of your modules: which phrase every
   channel plays at every order, as numbers (`tracker4agents/plans.py`). `write.py --plans PLANS.jsonl` then draws one
   plan per song and follows it: the program lays the silences, copies the phrases that come back and transposes the
   moved ones, and the model writes only the phrases that are new. The songs are built like real ones, each on
   another plan. A plan also keeps how many notes each phrase starts in every bar of 16 rows: of six answers of the
   model, the writer keeps one that plays no phrase the channel already has and starts the number of notes closest
   to that, so the song is thin and full where the real one is. When every answer plays a known phrase, the model
   is asked again with the channel silent in the window before. The reserve holds no note and no file name, but
   each line describes one of your songs: keep it on your machine, like the dataset. Needs no retraining;
   `summary.json` says how far the written song follows its plan and the notes asked and written at each order.
   A reserve built before 30 December 2026 has no note counts: build it again.

## Several nights

```sh
python training/train.py DATASET --model BASE --output RUN --passes 1 --hours 8 --evaluate-every 1000 --evaluation-examples 300
python training/train.py DATASET --model BASE --output RUN --resume --hours 8 --evaluate-every 1000     # the next night
```

`--passes 1` sets the length of the whole run (one reading of every example); `--hours` ends the night. The run writes
its state in `RUN/last/` every `--save-every` steps (250) and when it stops: weights, optimizer, learning rate and place
in the data. `--resume` goes on exactly where it was; the options that decide what is trained are those of the first
night, and others are refused. To take the machine back earlier, create an empty file named `STOP` in `RUN` or press
Ctrl+C: the current step ends and the state is saved. After a power cut, at most `--save-every` steps are lost.

`RUN/adapter/` holds the weights of the best evaluation so far, so a song can be written after the first night. The
learning rate only comes down at the end of the whole run: a half-finished run is not at its best yet.

Checked on 22 December 2026 with a tiny model on the processor (`--device cpu`): a run stopped twice and resumed ends
with exactly the weights of a run that never stopped. On 27 December 2026
the 3B run was stopped with `STOP` at steps 21 and 35 and resumed twice on the card, going on at the same step; with
`--memory 15` it held 14.1 GiB at 1,500 to 1,700 tokens per second.

## First measurements (3 December 2026, RTX 3090, 49 reference modules, 2,606 training examples)

| | Base alone | Base + LoRA (500 steps) | Small model from nothing |
| --- | --- | --- | --- |
| Loss on 2 held-out test songs, per completion token | 0.338 | 0.217 | 0.702 (best of 3,000 steps) |
| Valid channel answers out of 16, held-out songs (`sample.py`) | 15 | 16 | 10 |
| Training speed | — | 1,446 tokens/s | about 57,000 tokens/s |
| Training time | — | 40 min for 3.5 million tokens | about 13 min |

- These 49 songs are far too few to learn style: the control model learned them by heart (training loss 0.06, rising
  validation loss), and the two held-out songs are not a basis for a fine ranking. The gap between the base and
  nothing is large because the base already copies and continues patterns well; that is what the numbers show, not
  that the music is good.
- A night of 8 hours at the measured speed is about 42 million tokens. The training set held 96,000 tokens per module (two channel orders per window), so one night is one pass over about 440 modules, or about 870 with `--variants 1`. Two thousand modules are therefore four to five nights for a single pass (about half that with one variant). The validation loss had stopped improving by 300 to 500 steps here, which says little on two songs. Plan the corpus and the number of passes from your own `tokens.py` and `summary.json`.
- The base alone already follows the format when the prompt shows it; adapting adds little there. From an empty song
  it writes nothing at all (every channel empty), so the adapted model is what makes songs from nothing possible. In a first full
  song (4 patterns, 4 channels) one channel answer in 32 had to be drawn again and none was left empty. That is
  format, not music: judge the songs by ear.
