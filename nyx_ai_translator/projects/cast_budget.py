"""Bound a text-only cast or benchmark request before sending any dialogue."""
from decimal import Decimal
import json
import re

from nyx_ai_translator.providers.http import json_get


def bounded_options(model, messages, budget):
    options, _ = request_bound(model, messages, budget)
    return options


def request_bound(model, messages, budget, *, benchmark_routes=None):
    """Return pinned request options and their maximum charge. Cache only within a benchmark run."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", model):
        raise ValueError("A fixed OpenRouter model is required for a capped cast draft.")
    cap = Decimal(str(budget))
    if not cap.is_finite() or not 0 < cap <= 1:
        raise ValueError("Choose a spending limit above zero and at most $1.")
    try:
        if benchmark_routes is not None and model in benchmark_routes:
            routes = benchmark_routes[model]
        else:
            routes = json_get("https://openrouter.ai/api/v1/models/" + model + "/endpoints", timeout=10)["data"]["endpoints"]
            if not isinstance(routes, list):
                raise ValueError
            if benchmark_routes is not None:
                benchmark_routes[model] = routes
    except Exception as exc:
        raise ValueError("Could not verify route pricing. No cast-draft request was sent.") from exc
    choices = []
    for route in routes:
        try:
            tag = route["tag"]
            temperature = reasoning = False
            if benchmark_routes is not None:
                supported = route.get("supported_parameters")
                if not isinstance(supported, list) or not {"max_tokens", "response_format"} <= set(supported):
                    continue
                output_limit = route.get("max_completion_tokens")
                if type(route.get("context_length")) is not int or (
                        output_limit is not None and (type(output_limit) is not int or output_limit <= 0)):
                    continue
                temperature = "temperature" in supported
                reasoning = "reasoning" in supported
            if not {"prompt", "completion"} <= route["pricing"].keys():
                continue
            tiers = [route["pricing"], *route["pricing"].get("overrides", [])]
            def rate(field, fallback=None):
                values = [Decimal(str(tier.get(field, fallback))) for tier in tiers if field in tier or fallback is not None]
                if not values or not all(v.is_finite() and v >= 0 for v in values):
                    raise ValueError
                return max(values)
            prompt, completion = rate("prompt"), rate("completion")
            input_rate = max(prompt, rate("input_cache_write", 0), rate("input_cache_read", 0))
            if not isinstance(tag, str) or not tag.strip() or rate("request", 0) or rate("internal_reasoning", 0) > completion:
                continue
            # For OpenAI byte-BPE text, one token per UTF-8 byte overbounds the content.
            # Reserve another 1024 tokens plus framing for the fixed text-only request.
            # For an unfamiliar tokenizer use the route's whole context, never a chars/4 estimate.
            context = int(route["context_length"])
            if context <= 0:
                continue
            n = min(context, len(json.dumps(messages, ensure_ascii=False).encode()) + 1024 + len(messages)*32) if model.startswith("openai/") else context
            remaining = cap - input_rate*n
            if remaining <= 0:
                continue
            output = min(6000, int(route.get("max_completion_tokens") or 6000),
                         int(remaining/completion) if completion else 6000)
            charge = input_rate*n + completion*output
            if output < 256 or charge > cap:
                continue
            choices.append((output, -charge, tag, prompt, completion, temperature, reasoning))
        except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
            continue
    if not choices:
        raise ValueError("No verified route fits the spending limit. No cast-draft request was sent.")
    output, negative_cost, tag, prompt, completion, temperature, reasoning = max(choices)
    options = {"max_tokens":output, "provider":{"only":[tag], "allow_fallbacks":False, "require_parameters":True,
               "max_price":{"prompt":float(prompt*1_000_000),"completion":float(completion*1_000_000),"request":0}}}
    if temperature:
        options["temperature"] = 0
    if reasoning:
        options["reasoning"] = {"effort": "low"}
    return options, -negative_cost
