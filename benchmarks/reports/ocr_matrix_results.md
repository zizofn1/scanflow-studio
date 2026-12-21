# ScanFlow Studio OCR Benchmark Matrix Results

- **CPU:** Intel(R) Core(TM) Ultra 5 135U (12c / 14t)
- **RAM:** 15.43 GB
- **OpenVINO:** 2026.5.1-23908-ab249a03430-releases/2026/5.1 | Devices: `['CPU', 'GPU', 'NPU']`
- **ONNX Runtime:** 1.24.4 | Providers: `['DmlExecutionProvider', 'CPUExecutionProvider']`
- **NNCF:** 3.5.0
- **Corpus:** 3 real chapters — KR (29 imgs), CN (32 imgs), EN (31 imgs) = **92 images**, 304 baseline bubbles
- **Models mutated:** `False`

| Candidate | Category | Status | Wall (s) | Speedup | img/s | Box Recall | Char F1 | KR/CN/EN F1 | ΔBubbles | Peak RAM | Cold / Warm | `.cl_cache` | Notes |
|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---|---:|---|
| `B0_baseline_cpu_1w` | Baseline | **PASS** | 51.83 | **1.00x** | 1.77 | 100.0% | 100.0% | 100.0 / 100.0 / 100.0 | +0.0% | 2726 MB | 0.89s / - | 0 | Current WebtoonOCREngine 1w t=8 |
| `B1_baseline_stage_2w` | Baseline | **PASS** | 52.07 | **1.00x** | 1.77 | 100.0% | 100.0% | 100.0 / 100.0 / 100.0 | +0.0% | 2740 MB | 1.63s / - | 0 | Current ocr_stage 2w shared stream=1 |
| `A1_ov_cpu_2w_s2_t8` | 1A-OV-CPU | **PASS** | 50.25 | **1.03x** | 1.83 | 99.0% | 99.4% | 99.2 / 99.6 / 99.5 | -0.3% | 3259 MB | 1.35s / - | 0 | LLM-safe CPU budget |
| `A2_ov_cpu_4w_s4_t12` | 1A-OV-CPU | **PASS** | 37.92 | **1.37x** | 2.43 | 99.0% | 99.4% | 99.2 / 99.6 / 99.5 | -0.3% | 4649 MB | 1.33s / - | 0 | 4 streams / 12t |
| `A3_ov_cpu_6w_throughput_t12` | 1A-OV-CPU | **PASS** | 36.48 | **1.42x** | 2.52 | 99.0% | 99.4% | 99.2 / 99.6 / 99.5 | -0.3% | 5965 MB | 1.31s / - | 0 | THROUGHPUT hint (6 streams) |
| `A4_ov_cpu_8w_s8_t14` | 1A-OV-CPU | **PASS** | 41.81 | **1.24x** | 2.20 | 99.0% | 99.4% | 99.2 / 99.6 / 99.5 | -0.3% | 6832 MB | 1.39s / - | 0 | 8 streams / 14t |
| `A5_ov_cpu_6w_fp32_explicit` | 1A-OV-CPU | **PASS** | 41.85 | **1.24x** | 2.20 | 99.0% | 99.4% | 99.2 / 99.6 / 99.5 | -0.3% | 5826 MB | 1.02s / - | 0 | Explicit FP32 |
| `A6_ov_cpu_6w_bf16_hint` | 1A-OV-CPU | **PASS** | 41.25 | **1.26x** | 2.23 | 99.0% | 99.4% | 99.2 / 99.6 / 99.5 | -0.3% | 5892 MB | 1.36s / - | 0 | BF16 hint check |
| `B2_ov_gpu_full_static` | 1B-OV-GPU | **LOW_PARITY** | 16.19 | **3.20x** | 5.68 | 97.4% | 98.7% | 98.7 / 98.6 / 98.7 | -2.0% | 5144 MB | 9.90s / 9.37s | 0 | Static det+rec LATENCY |
| `B3_ov_hybrid_gpu_det_cpu_rec_4w` | 1B-OV-GPU | **LOW_PARITY** | 16.93 | **3.06x** | 5.43 | 97.4% | 98.8% | 98.7 / 98.5 / 99.2 | -2.3% | 3532 MB | 3.99s / 1.96s | 0 | GPU static det + CPU rec |
| `C1_ov_hybrid_npu_det_cpu_rec_4w` | 1C-OV-NPU | **PASS** | 15.76 | **3.29x** | 5.84 | 98.4% | 98.8% | 98.7 / 98.5 / 99.2 | -1.3% | 3477 MB | 56.45s / 0.74s | 0 | NPU static det + CPU rec |
| `C2_ov_hetero_npu_plus_cpu_det_6w` | 1C-OV-NPU | **PASS** | 23.30 | **2.22x** | 3.95 | 98.7% | 99.1% | 99.2 / 98.7 / 99.2 | -1.0% | 5776 MB | 67.96s / 0.95s | 0 | 2 NPU + 4 CPU det + 6 CPU rec |
| `D1_ort_cpu_6w` | 1D-ORT | **PASS** | 93.44 | **0.55x** | 0.98 | 98.4% | 99.0% | 99.2 / 98.3 / 99.2 | -0.7% | 4702 MB | 0.52s / - | 0 | ORT CPU 6w intra=2 |
| `D2_ort_dml_hybrid_4w` | 1D-ORT | **PASS** | 42.14 | **1.23x** | 2.18 | 98.0% | 98.8% | 98.7 / 98.5 / 99.2 | -1.6% | 3594 MB | 1.15s / - | 0 | DirectML static det + CPU rec |
| `E1_ov_int8_det_cpu_6w` | 1E-INT8 | **PASS** | 23.95 | **2.16x** | 3.84 | 98.0% | 99.2% | 99.6 / 98.3 / 99.1 | -1.3% | 4508 MB | 2.26s / - | 0 | In-mem INT8 det (PTQ 26.0s) + FP16 rec |
| `E2_ov_int8_det_npu_hybrid_4w` | 1E-INT8 | **PASS** | 18.70 | **2.77x** | 4.92 | 98.7% | 98.9% | 98.9 / 98.3 / 99.2 | +0.3% | 3298 MB | 56.23s / - | 0 | In-mem INT8 det NPU + FP16 rec CPU |
| `F1_algo_prefilter_grad_safe` | 2-Algo | **PASS** | 48.09 | **1.08x** | 1.91 | 99.0% | 99.4% | 99.2 / 99.6 / 99.5 | -0.3% | 6498 MB | 1.45s / - | 0 | Skipped 4 slices |
| `F2_algo_fast_blob_width_det_736` | 2-Algo | **PASS** | 34.69 | **1.49x** | 2.65 | 98.7% | 99.1% | 99.2 / 98.6 / 99.2 | -0.7% | 5583 MB | 1.33s / - | 0 | Width-governed 736 + blob |
| `F2b_algo_width_det_736_ov120` | 2-Algo | **PASS** | 38.73 | **1.34x** | 2.38 | 98.7% | 99.1% | 99.2 / 98.6 / 99.2 | -0.7% | 5564 MB | 0.91s / - | 0 | Overlap=120 vs 200 |
| `F3_algo_fast_blob_width_det_640` | 2-Algo | **LOW_PARITY** | 33.06 | **1.57x** | 2.78 | 97.4% | 98.9% | 99.2 / 97.9 / 98.9 | -0.7% | 5228 MB | 1.48s / - | 0 | Width-governed 640 |
| `F4_algo_fast_blob_width_det_960` | 2-Algo | **PASS** | 45.63 | **1.14x** | 2.02 | 98.4% | 99.0% | 98.9 / 99.4 / 99.1 | -0.7% | 6421 MB | 1.35s / - | 0 | Width-governed 960 |
| `F5_algo_rec_batch16_cross_slice` | 2-Algo | **PASS** | 41.86 | **1.24x** | 2.20 | 98.7% | 99.1% | 99.2 / 98.5 / 99.2 | -0.7% | 6406 MB | 0.84s / - | 0 | rec_batch=16 cross-slice |
| `F6_algo_rec_batch24_cross_slice` | 2-Algo | **PASS** | 40.79 | **1.27x** | 2.26 | 98.7% | 99.1% | 99.2 / 98.5 / 99.2 | -0.7% | 6726 MB | 0.87s / - | 0 | rec_batch=24 cross-slice |
| `W1_combined_ov_cpu_6w` | 3-Combined | **PASS** | 44.06 | **1.18x** | 2.09 | 98.7% | 99.1% | 99.2 / 98.5 / 99.2 | -0.7% | 6623 MB | 1.57s / - | 0 | Algo+6w CPU streams=6 t=12 |
| `W2_combined_npu_hybrid_4w` | 3-Combined | **PASS** | 20.80 | **2.49x** | 4.42 | 98.4% | 98.8% | 98.7 / 98.5 / 99.2 | -1.3% | 4212 MB | 93.61s / 0.80s | 0 | Algo+NPU det + 4w CPU rec |
| `W2_llm_safe_npu_hybrid_3w` | 3-Combined | **PASS** | 21.96 | **2.36x** | 4.19 | 98.4% | 98.8% | 98.7 / 98.5 / 99.2 | -1.3% | 3872 MB | 74.76s / - | 0 | LLM-safe: NPU det + 3w/8t CPU rec |
| `W3_combined_hetero_npu_cpu_6w` | 3-Combined | **PASS** | 30.82 | **1.68x** | 2.98 | 98.7% | 99.1% | 99.2 / 98.7 / 99.2 | -1.0% | 6591 MB | 84.52s / 0.97s | 0 | Algo+2 NPU+4 CPU det+6 CPU rec |
