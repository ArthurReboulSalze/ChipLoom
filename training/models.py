"""Load a phrase model for writing or scoring: the base alone, the base with a LoRA adapter, or a scratch model.

`PhraseModel(base, adapter, scratch)` reads everything from local folders. A scratch model (`train.py --scratch`)
uses the tokenizer of the base, with a compact vocabulary of the tokens its training set holds: the text is cut
into the same tokens, so the losses of the three kinds can be compared token by token. `encode`, `decode` and
`generate` hide that difference. Used by `sample.py`, `write.py` and `evaluate.py`; needs the training environment.
"""
from __future__ import annotations

from array import array
import json
import os
from pathlib import Path

UNKNOWN = 0   # compact vocabulary: a token the training set never held (also the padding)
STOPS = ("\nend", "\nch")   # what follows a channel in phrase text


def compact(examples: list, lookup: dict[int, int], ignore: int) -> int:
    """Rewrite (ids, labels) examples in place to a compact vocabulary; returns the count of unknown tokens."""
    unknown = 0
    for position, (ids, labels) in enumerate(examples):
        unknown += sum(token not in lookup for token in ids)
        examples[position] = (array("i", [lookup.get(token, UNKNOWN) for token in ids]),
                              array("i", [label if label == ignore else lookup.get(label, UNKNOWN) for label in labels]))
    return unknown


class PhraseModel:
    def __init__(self, base: Path, adapter: Path | None = None, scratch: Path | None = None):
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("USE_HUB_KERNELS", "NO")
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        self.torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(str(base))
        self.lookup: dict[int, int] | None = None
        self.vocabulary: list[int] = []
        model = AutoModelForCausalLM.from_pretrained(str(scratch or base), dtype=torch.bfloat16).to("cuda")
        if scratch:
            self.vocabulary = json.loads((scratch / "vocabulary.json").read_text(encoding="utf-8"))
            self.lookup = {token: index for index, token in enumerate(self.vocabulary, 1)}
        elif adapter:
            from peft import PeftModel
            # Merged into the base weights: writing is then as fast as with the base alone.
            model = PeftModel.from_pretrained(model, str(adapter)).merge_and_unload()
        self.model = model.eval()
        self.end = self.lookup[self.tokenizer.eos_token_id] if self.lookup else self.tokenizer.eos_token_id

    def encode(self, text: str) -> list[int]:
        ids = self.tokenizer(text, add_special_tokens=False)["input_ids"]
        return [self.lookup.get(token, UNKNOWN) for token in ids] if self.lookup else ids

    def decode(self, ids: list[int]) -> str:
        if self.lookup:
            ids = [self.vocabulary[token - 1] for token in ids if token != UNKNOWN]
        return self.tokenizer.decode(ids, skip_special_tokens=True)

    def generate(self, prompt: str, count: int = 1, max_new_tokens: int = 512, temperature: float = 0.9,
                 top_p: float = 0.95) -> tuple[list[str], int]:
        """(`count` continuations of the prompt, tokens written). Each stops at the end of the channel."""
        from transformers import StoppingCriteria, StoppingCriteriaList
        torch, decode = self.torch, self.decode
        start = self.encode(prompt)

        class ChannelEnd(StoppingCriteria):
            def __call__(self, input_ids, scores, **kwargs):
                tail = input_ids[:, max(len(start), input_ids.shape[1] - 6):].tolist()
                return torch.tensor([any(stop in decode(ids) for stop in STOPS) for ids in tail], device=input_ids.device)

        ids = torch.tensor([start], device="cuda")
        options = {"do_sample": True, "temperature": temperature, "top_p": top_p} if temperature > 0 else {"do_sample": False}
        with torch.no_grad():
            output = self.model.generate(input_ids=ids, attention_mask=torch.ones_like(ids), max_new_tokens=max_new_tokens,
                                         num_return_sequences=count, eos_token_id=self.end, pad_token_id=self.end,
                                         stopping_criteria=StoppingCriteriaList([ChannelEnd()]), **options)
        answers, written = [], 0
        for sequence in output[:, len(start):].tolist():
            kept = sequence[:sequence.index(self.end)] if self.end in sequence else sequence
            written += len(kept)
            answers.append(self.decode(kept))
        return answers, written
