"""Shared multi-family Tinker renderer/tokenizer helpers (Inkling, Qwen, DeepSeek)."""

import inspect
import tinker
from tinker_cookbook import hyperparam_utils, model_info, renderers, tokenizer_utils


def select_renderer_name(model_name, mode="non-thinking", effort=None):
    """Pick the best renderer name for model_name, mode ('non-thinking' or 'thinking'), and effort."""
    try:
        names = list(model_info.get_recommended_renderer_names(model_name))
    except KeyError:
        base = model_name.split(":")[0]
        if base.startswith("deepseek-ai/DeepSeek-V4.1-Flash"):
            names = list(model_info.get_recommended_renderer_names("deepseek-ai/DeepSeek-V4.1-Flash-1017"))
        else:
            raise
    if mode == "non-thinking":
        for n in names:
            if "disable_thinking" in n:
                return n
        return names[0]
    if effort is not None:
        bucket = "low_reasoning" if effort <= 0.35 else ("high_reasoning" if effort <= 0.75 else "xhigh_reasoning")
        for n in names:
            if n.endswith(bucket):
                return n
    return names[0]


def get_lr_for_model(model_name):
    try:
        return float(hyperparam_utils.get_lr(model_name))
    except Exception:
        base = model_name.split(":")[0]
        if base.startswith("deepseek-ai/DeepSeek-V4.1-Flash"):
            return float(hyperparam_utils.get_lr("deepseek-ai/DeepSeek-V4.1-Flash-1017"))
        raise


def _accepts_effort(fn):
    return "effort" in inspect.signature(fn).parameters


def load_renderer(model_name, mode="non-thinking", effort=None):
    """Return (tokenizer, renderer_name, renderer, prefill_toks)."""
    tok = tokenizer_utils.get_tokenizer(model_name)
    rname = select_renderer_name(model_name, mode=mode, effort=effort)
    renderer = renderers.get_renderer(rname, tok)
    if (
        mode == "thinking"
        and effort is not None
        and not _accepts_effort(renderer.build_generation_prompt)
        and not rname.endswith(("low_reasoning", "high_reasoning", "xhigh_reasoning"))
    ):
        raise ValueError(
            f"Renderer {rname!r} for {model_name} does not support configurable thinking --effort={effort}; "
            "omit --effort or use a model/renderer with reasoning effort support."
        )
    prefill_toks = []
    if mode == "non-thinking" and _accepts_effort(renderer.build_generation_prompt):
        # Inkling TmlV0Renderer requires [<|message_model|>, <|content_text|>] prefill to disable thinking.
        probe = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}]
        prompt_toks = renderer.build_generation_prompt(probe[:1], effort=0.0).to_ints()
        sft_input, _ = renderer.build_supervised_example(probe, effort=0.0)
        sft_toks = sft_input.to_ints()
        assert sft_toks[: len(prompt_toks)] == prompt_toks, "SFT tokens do not start with generation prompt"
        prefill = sft_toks[len(prompt_toks) : len(prompt_toks) + 2]
        decoded = tok.decode(prefill)
        assert decoded == "<|message_model|><|content_text|>", f"unexpected prefill tokens: {prefill} -> {decoded!r}"
        prefill_toks = prefill
    return tok, rname, renderer, prefill_toks


def build_generation_prompt(renderer, prompt_text, mode, effort, prefill_toks):
    msgs = [{"role": "user", "content": prompt_text}]
    if _accepts_effort(renderer.build_generation_prompt):
        if mode == "non-thinking":
            toks = renderer.build_generation_prompt(msgs, effort=0.0).to_ints() + prefill_toks
            return tinker.ModelInput.from_ints(toks)
        return renderer.build_generation_prompt(msgs, effort=effort)
    return renderer.build_generation_prompt(msgs)


def build_supervised_example(renderer, messages, effort=0.0):
    if _accepts_effort(renderer.build_supervised_example):
        return renderer.build_supervised_example(messages, effort=effort)
    return renderer.build_supervised_example(messages)


def decode_response_text(renderer, tok, prefill_toks, seq_tokens):
    """Return (assistant_text, parse_status_str) across Inkling, Qwen, and DeepSeek renderers."""
    full_toks = list(prefill_toks) + list(seq_tokens)
    parsed_msg, parse_status = renderer.parse_response(full_toks)
    status_str = str(parse_status)
    text = ""
    if parse_status == "stop_sequence" or status_str.endswith("stop_sequence"):
        text = renderers.get_text_content(parsed_msg) or ""
    if not text:
        raw = tok.decode(full_toks)
        if "<|content_text|>" in raw:
            text = raw.split("<|content_text|>")[-1].split("<|end_message|>")[0]
        else:
            if "</think>" in raw:
                raw = raw.split("</think>")[-1]
            for stop_tok in ("<|im_end|>", "<|end_message|>", "<|endoftext|>"):
                raw = raw.split(stop_tok)[0]
            text = raw.strip()
    return text, status_str
