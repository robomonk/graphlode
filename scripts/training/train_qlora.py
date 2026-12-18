"""Offline LoRA / 4-bit QLoRA student trainer with failed-<TRY> loss masking & Sky-T1 defaults.

Strictly offline (ESC-10; excluded from shipped Core wheel & Docker images).
  - Uses `scripts.training.sft_masking.tokenize_with_assistant_mask` (`mask_failed_try=True`
    default) so blocked `<TRY>` tool calls get `-100` loss while `<think>` + `<BACKTRACK>`
    recoveries remain supervised.
  - Sky-T1 defaults: LoRA `r=64`, `lr=1e-4`, `epochs=2.0`, `max_length=12288`, thinking ON.
  - GPU imports (`torch`, `peft`, `transformers`, `datasets`) are lazy inside `main()` so
    CPU tests, linting, and static typing work without GPU packages installed.
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.training.sft_masking import (  # noqa: E402
    find_failed_try_assistant_indices,
    tokenize_with_assistant_mask,
)

__all__ = ["find_failed_try_assistant_indices", "main", "tokenize_with_assistant_mask"]


def main() -> None:
    import torch  # type: ignore[import-not-found]
    from datasets import Dataset  # type: ignore[import-not-found]
    from peft import (  # type: ignore[import-not-found]
        LoraConfig,
        PeftModel,
        get_peft_model,
        prepare_model_for_kbit_training,
    )
    from transformers import (  # type: ignore[import-not-found]
        AutoModelForCausalLM,
        AutoTokenizer,
        BitsAndBytesConfig,
        Trainer,
        TrainingArguments,
    )

    class AssistantOnlyLogitTrainer(Trainer):  # type: ignore[misc]
        """Project lm_head ONLY on unmasked assistant tokens (~10x less VRAM on 152k-vocab Qwen)."""

        def compute_loss(
            self,
            model: Any,
            inputs: dict[str, Any],
            return_outputs: bool = False,
            **kwargs: Any,
        ) -> Any:
            labels = inputs.pop("labels")
            causal_lm = model.base_model.model
            out = causal_lm.model(**inputs, use_cache=False)
            hidden = out.last_hidden_state[:, :-1, :]
            shift_labels = labels[:, 1:]
            mask = shift_labels != -100
            if not mask.any():
                loss = hidden.sum() * 0.0
            else:
                sel_hidden = hidden[mask]
                sel_labels = shift_labels[mask]
                logits = causal_lm.lm_head(sel_hidden).float()
                loss = torch.nn.functional.cross_entropy(logits, sel_labels)
            return (loss, out) if return_outputs else loss

    class PadCollator:
        def __init__(self, pad_token_id: int) -> None:
            self.pad_token_id = pad_token_id

        def __call__(self, features: list[dict[str, Any]]) -> dict[str, Any]:
            max_len = max(len(f["input_ids"]) for f in features)
            max_len = ((max_len + 7) // 8) * 8
            bs = len(features)
            input_ids = torch.full((bs, max_len), self.pad_token_id, dtype=torch.long)
            attention_mask = torch.zeros((bs, max_len), dtype=torch.long)
            labels = torch.full((bs, max_len), -100, dtype=torch.long)
            for idx, f in enumerate(features):
                seq_len = len(f["input_ids"])
                input_ids[idx, :seq_len] = torch.tensor(f["input_ids"], dtype=torch.long)
                attention_mask[idx, :seq_len] = torch.tensor(f["attention_mask"], dtype=torch.long)
                labels[idx, :seq_len] = torch.tensor(f["labels"], dtype=torch.long)
            return {
                "input_ids": input_ids,
                "attention_mask": attention_mask,
                "labels": labels,
            }

    ap = argparse.ArgumentParser(description="Graphlode Offline Student LoRA/QLoRA Trainer")
    ap.add_argument("--base-model", required=True)
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--adapter-out", required=True)
    ap.add_argument("--merged-out", required=True)
    ap.add_argument("--epochs", type=float, default=2.0)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--max-length", type=int, default=12288)
    ap.add_argument("--lora-r", type=int, default=64)
    ap.add_argument("--grad-accum", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--disable-thinking", action="store_true")
    ap.add_argument("--no-mask-failed-try", action="store_true")
    ap.add_argument("--bf16-lora", action="store_true")
    args = ap.parse_args()

    os.environ.setdefault("HF_HOME", str(Path("~/.cache/huggingface").expanduser()))
    t0 = time.perf_counter()

    rows = [
        json.loads(line)
        for line in Path(args.dataset).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    print(f"Loaded {len(rows)} training examples from {args.dataset}", flush=True)

    tokenizer = AutoTokenizer.from_pretrained(args.base_model, trust_remote_code=False)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    mask_failed_try = not args.no_mask_failed_try
    tokenized = [
        tokenize_with_assistant_mask(
            r,
            tokenizer,
            args.max_length,
            disable_thinking=args.disable_thinking,
            mask_failed_try=mask_failed_try,
        )
        for r in rows
    ]
    total_masked_turns = sum(x["masked_failed_try_turns"] for x in tokenized)
    tokenized = [
        {"input_ids": x["input_ids"], "attention_mask": x["attention_mask"], "labels": x["labels"]}
        for x in tokenized
        if any(lb != -100 for lb in x["labels"])
    ]
    total_toks = sum(len(x["input_ids"]) for x in tokenized)
    asst_toks = sum(sum(1 for lb in x["labels"] if lb != -100) for x in tokenized)
    print(
        f"Tokenized {len(tokenized)} valid rows | mask_failed_try={mask_failed_try} "
        f"(masked_bad_turns={total_masked_turns}) | total_toks={total_toks} | "
        f"assistant_supervised_toks={asst_toks} ({100.0 * asst_toks / max(1, total_toks):.1f}%)",
        flush=True,
    )

    ds = Dataset.from_list(tokenized).shuffle(seed=args.seed)

    if args.bf16_lora:
        model = AutoModelForCausalLM.from_pretrained(
            args.base_model,
            device_map="auto",
            dtype=torch.bfloat16,
            attn_implementation="sdpa",
        )
        model.config.use_cache = False
        model.enable_input_require_grads()
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    else:
        bnb_cfg = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=torch.bfloat16,
        )
        model = AutoModelForCausalLM.from_pretrained(
            args.base_model,
            quantization_config=bnb_cfg,
            device_map="auto",
            dtype=torch.bfloat16,
            attn_implementation="sdpa",
        )
        model.config.use_cache = False
        model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=True)

    lora_cfg = LoraConfig(
        r=args.lora_r,
        lora_alpha=args.lora_r * 2,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=[
            "q_proj",
            "k_proj",
            "v_proj",
            "o_proj",
            "gate_proj",
            "up_proj",
            "down_proj",
        ],
    )
    model = get_peft_model(model, lora_cfg)
    model.print_trainable_parameters()

    adapter_out = Path(args.adapter_out)
    adapter_out.mkdir(parents=True, exist_ok=True)
    train_args = TrainingArguments(
        output_dir=str(adapter_out / "checkpoints"),
        num_train_epochs=args.epochs,
        per_device_train_batch_size=1,
        gradient_accumulation_steps=args.grad_accum,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        warmup_steps=4,
        bf16=True,
        logging_steps=4,
        disable_tqdm=False,
        save_strategy="no",
        optim="paged_adamw_8bit",
        gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
        seed=args.seed,
        report_to="none",
    )

    trainer = AssistantOnlyLogitTrainer(
        model=model,
        args=train_args,
        train_dataset=ds,
        data_collator=PadCollator(tokenizer.pad_token_id),
    )
    train_res = trainer.train()
    model.save_pretrained(str(adapter_out))
    tokenizer.save_pretrained(str(adapter_out))
    print(f"Saved adapter -> {adapter_out} | train_loss={train_res.training_loss:.4f}", flush=True)

    del trainer, model
    gc.collect()
    torch.cuda.empty_cache()

    print(f"Merging adapter into BF16 weights on CPU -> {args.merged_out} ...", flush=True)
    base_cpu = AutoModelForCausalLM.from_pretrained(
        args.base_model,
        dtype=torch.bfloat16,
        device_map="cpu",
        low_cpu_mem_usage=True,
    )
    merged = PeftModel.from_pretrained(base_cpu, str(adapter_out)).merge_and_unload()
    merged_out = Path(args.merged_out)
    merged_out.mkdir(parents=True, exist_ok=True)
    merged.save_pretrained(str(merged_out), safe_serialization=True)
    tokenizer.save_pretrained(str(merged_out))

    meta = {
        "base_model": args.base_model,
        "dataset": args.dataset,
        "n_rows": len(tokenized),
        "masked_failed_try_turns": total_masked_turns,
        "mask_failed_try": mask_failed_try,
        "total_toks": total_toks,
        "assistant_toks": asst_toks,
        "epochs": args.epochs,
        "lr": args.lr,
        "lora_r": args.lora_r,
        "train_loss": round(float(train_res.training_loss), 5),
        "wall_sec": round(time.perf_counter() - t0, 1),
    }
    (adapter_out / "train_meta.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf-8"
    )
    print("TRAINING + MERGE COMPLETE:", json.dumps(meta, indent=2), flush=True)


if __name__ == "__main__":
    main()
