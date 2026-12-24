"""Offline unit tests for scripts/format_dpo_dataset.py and colab/ package."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import opencc

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import colab.eval_suite as eval_suite  # noqa: E402
import scripts.format_dpo_dataset as dpo_fmt  # noqa: E402
from translator import DEFAULT_MAX_CTX_CHARS, build_hy_mt_prompt  # noqa: E402


def test_pre_dpo_filtering_and_normalization():
    assert dpo_fmt.check_pre_dpo_drop_reason({"text": "", "chosen": "أهلاً", "rejected": "مرحبا"})[0] == "empty_fields"
    assert dpo_fmt.check_pre_dpo_drop_reason({"text": "hi", "chosen": "أهلاً", "rejected": "أهلاً"})[0] == "identical_pair"
    assert dpo_fmt.check_pre_dpo_drop_reason({"text": "안녕", "chosen": "مرحبا 안녕", "rejected": "سلام"})[0] == "cjk_hangul_leak_chosen"

    # Legitimate non-Arabic pass-through is kept
    reason, chosen_n, rej_n = dpo_fmt.check_pre_dpo_drop_reason(
        {"text": ">0xDEADBEEF", "chosen": ">0xDEADBEEF", "rejected": ">رمز ميت"}
    )
    assert reason is None
    assert chosen_n == ">0xDEADBEEF"
    assert rej_n == ">رمز ميت"

    # Orthographic errors in rejected are preserved (only .strip())
    reason2, c2, r2 = dpo_fmt.check_pre_dpo_drop_reason(
        {"text": "really", "chosen": "حقاً..  أنتِ", "rejected": "حقا..  أنت"}
    )
    assert reason2 is None
    assert c2 == "حقًا... أنتِ"
    assert r2 == "حقا..  أنت"


def test_sft_lookup_reuse_and_standalone_fallback():
    t2s = opencc.OpenCC("t2s")
    s2t = opencc.OpenCC("s2t")

    matched_prompt = build_hy_mt_prompt(
        "Hello!", ["Wait!"], max_ctx_chars=DEFAULT_MAX_CTX_CHARS, force_unified_prefix=True
    )
    sft_lookup = {
        ("s1", "ch1", "b1"): {
            "prompt": matched_prompt,
            "zh_script": None,
            "has_ctx": True,
            "has_glossary": False,
        }
    }
    raw_rows = [
        {
            "id": "b1", "series": "s1", "canonical_series": "s1", "chapter": "ch1",
            "lang": "en", "category": "drama", "error_type": ["meaning"],
            "text": "Hello!", "chosen": "مرحبًا!", "rejected": "أهلًا!",
        },
        {
            "id": "b2", "series": "zh_s", "canonical_series": "zh_s", "chapter": "ch1",
            "lang": "zh", "category": "murim", "error_type": ["term"],
            "text": "張三來了", "chosen": "جاء تشانغ سان", "rejected": "جاء شخص",
        },
    ]
    glossaries = {"zh_s": {"張三": {"ar": "تشانغ سان", "gender": "male"}}}

    recs, stats = dpo_fmt.format_dpo_records(raw_rows, sft_lookup, glossaries, t2s=t2s, s2t=s2t)
    assert len(recs) == 2
    assert stats["sft_matched"] == 1
    assert stats["fallback_built"] == 1

    # Exact schema check
    assert set(recs[0].keys()) == {"prompt", "chosen", "rejected", "meta"}
    assert recs[0]["prompt"] == [{"role": "user", "content": matched_prompt}]
    assert recs[0]["chosen"] == [{"role": "assistant", "content": "مرحبًا!"}]
    assert recs[0]["rejected"] == [{"role": "assistant", "content": "أهلًا!"}]
    assert recs[0]["meta"]["has_ctx"] is True
    assert recs[0]["meta"]["has_glossary"] is False

    expected_zh = build_hy_mt_prompt(
        "張三來了", [], max_ctx_chars=DEFAULT_MAX_CTX_CHARS, glossary=glossaries["zh_s"], force_unified_prefix=True
    )
    assert recs[1]["prompt"][0]["content"] == expected_zh
    assert recs[1]["meta"]["zh_script"] == "hant"
    assert recs[1]["meta"]["has_glossary"] is True


def test_canonical_series_zero_overlap_split_and_cli(tmp_path: Path):
    rows = []
    for i in range(10):
        lang = ["kr", "en", "zh"][i % 3]
        rows.append(
            {
                "id": f"b{i}", "series": f"ser_{i}", "canonical_series": f"canon_{i}",
                "chapter": "ch1", "lang": lang, "category": "action", "error_type": ["literal"],
                "text": f"Line {i}", "chosen": f"ترجمة {i}", "rejected": f"سيئ {i}",
            }
        )
    in_file = tmp_path / "dpo_8000.jsonl"
    out_dir = tmp_path / "out"
    in_file.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    args = [
        "--input", str(in_file),
        "--output-dir", str(out_dir),
        "--no-sft-lookup",
        "--glossary-root", str(tmp_path / "no_gloss"),
        "--val-ratio", "0.30",
        "--seed", "42",
    ]
    assert dpo_fmt.main(args + ["--dry-run"]) == 0
    assert not out_dir.exists()

    assert dpo_fmt.main(args) == 0
    tr = [json.loads(l) for l in (out_dir / "dpo_train.jsonl").read_text(encoding="utf-8").splitlines()]
    va = [json.loads(l) for l in (out_dir / "dpo_val.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(tr) + len(va) == 10
    assert len(va) >= 3
    tr_c = {r["meta"]["canonical_series"] for r in tr}
    va_c = {r["meta"]["canonical_series"] for r in va}
    assert tr_c.isdisjoint(va_c)
    assert (out_dir / "dpo_format_report.md").exists()


def test_colab_notebooks_valid_and_eval_suite(tmp_path: Path):
    specs = [
        ("train_1.8b_sft_dpo_gguf.ipynb", "tencent/Hy-MT3-1.8B", "Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf", "Hy-MT3-1.8B-MangaAR-v2-Q8_0.gguf"),
        ("train_7b_sft_dpo_gguf.ipynb", "tencent/Hy-MT3-7B", "Hy-MT3-7B-MangaAR-v2-Q4_K_M.gguf", "Hy-MT3-7B-MangaAR-v2-Q8_0.gguf"),
    ]
    for fname, base_id, q4_name, q8_name in specs:
        nb_path = REPO_ROOT / "colab" / fname
        assert nb_path.exists()
        nb = json.loads(nb_path.read_text(encoding="utf-8"))
        assert nb["nbformat"] == 4
        code_cells = [c for c in nb["cells"] if c["cell_type"] == "code"]
        assert len(code_cells) == 9
        # Cell 1 must install packages BEFORE any torch or HF imports
        cell1_src = "".join(code_cells[0]["source"])
        assert "%pip install" in cell1_src
        assert "import torch" not in cell1_src
        assert "import transformers" not in cell1_src

        all_src = ""
        for cell in nb["cells"]:
            assert cell["cell_type"] in ("markdown", "code")
            src = "".join(cell["source"])
            all_src += src + "\n"
            if cell["cell_type"] == "code":
                assert cell["execution_count"] is None
                assert isinstance(cell["outputs"], list)
                cleaned_lines = []
                for ln in src.splitlines():
                    stripped = ln.lstrip()
                    if stripped.startswith(("!", "%")):
                        indent = ln[: len(ln) - len(stripped)]
                        cleaned_lines.append(f"{indent}pass")
                    else:
                        cleaned_lines.append(ln)
                ast.parse("\n".join(cleaned_lines))

        # Required model IDs & no legacy HY-MT1.5
        assert base_id in all_src
        assert "HY-MT1.5" not in all_src

        # Deprecated / broken arguments must NOT exist anywhere in the notebooks
        assert "warmup_ratio" not in all_src
        assert "max_prompt_length" not in all_src
        assert "torch_dtype=" not in all_src
        assert "!python {" not in all_src

        # Required v5 / TRL 1.x / reconnect-safe / llama.cpp fixes must be present
        assert "transformers>=5.6.0" in all_src
        assert "trust_remote_code=True" in all_src
        assert 'attn_implementation="sdpa"' in all_src
        assert "group_by_length=True" in all_src
        assert "precompute_ref_log_probs=True" in all_src
        assert "warmup_steps" in all_src
        assert "dtype=torch.bfloat16" in all_src
        assert "select_columns" in all_src
        assert "enable_input_require_grads" in all_src
        assert "use_reentrant" in all_src
        assert "extract_ids" in all_src
        assert "find_latest_valid_checkpoint" in all_src
        assert "run_cmd" in all_src
        assert q4_name in all_src
        assert q8_name in all_src

    eval_suite_src = (REPO_ROOT / "colab" / "eval_suite.py").read_text(encoding="utf-8")
    assert "--single-turn" in eval_suite_src
    assert "--jinja" in eval_suite_src
    assert "stdin=subprocess.DEVNULL" in eval_suite_src
    assert "--tokenizer-dir" in eval_suite_src

    readme_text = (REPO_ROOT / "colab" / "README.md").read_text(encoding="utf-8")
    assert "tencent/Hy-MT3-1.8B" in readme_text
    assert "tencent/Hy-MT3-7B" in readme_text
    assert "HY-MT1.5" not in readme_text

    # Test eval_suite imatrix calibration + scoring
    val_chat = tmp_path / "val_chat.jsonl"
    dpo_val = tmp_path / "dpo_val.jsonl"
    out_txt = tmp_path / "imatrix.txt"
    val_chat.write_text(
        json.dumps({"messages": [{"role": "user", "content": "u1"}, {"role": "assistant", "content": "مرحبا"}], "meta": {"lang": "kr", "has_ctx": True}}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    dpo_val.write_text(
        json.dumps({"prompt": [{"role": "user", "content": "u2"}], "chosen": [{"role": "assistant", "content": "تشانغ سان"}], "rejected": [{"role": "assistant", "content": "x"}], "meta": {"lang": "zh", "zh_script": "hans", "has_glossary": True}}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    summary = eval_suite.build_imatrix_calibration(val_chat, dpo_val, out_txt, max_samples=10)
    assert summary["selected_samples"] == 2
    assert out_txt.exists()

    metrics = eval_suite.score_translation_outputs([
        {"output": "مرحبًا تشانغ سان!", "expected_glossary": ["تشانغ سان"]},
        {"output": "", "expected_glossary": []},
    ])
    assert metrics["count"] == 2
    assert metrics["empty_rate"] == 0.5
    assert metrics["glossary_hit_rate"] == 1.0
    assert metrics["cjk_hangul_leak_rate"] == 0.0
