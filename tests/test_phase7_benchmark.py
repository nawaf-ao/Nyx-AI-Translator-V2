from nyx_ai_translator.providers.benchmark import benchmark_matrix


def test_benchmark_matrix_exposes_speed_cost_usage_and_qa():
    rows = benchmark_matrix([{"routing": {"provider": "openrouter", "model": "model-a"}, "quality_mode": {"name": "refined"}, "usage": {"elapsed_seconds": 4.2, "request_count": 2, "total_tokens": 900, "cost": 0.01}, "multilingual_qa": {"status": "passed", "warnings": []}}])
    assert rows == [{"provider": "openrouter", "model": "model-a", "quality_mode": "refined", "elapsed_seconds": 4.2, "requests": 2, "tokens": 900, "cost": 0.01, "qa_status": "passed", "warning_count": 0}]
