# MinerU standard CUDA reproduction

- Date 2026-12-08
- GPU NVIDIA GeForce RTX 5060 Ti, 16,311 MiB, WDDM, NVIDIA driver 617.14
- Detached launch baseline VRAM 2,312 MiB. The earlier Codex job guard recorded 2,327 MiB.
- Source commit 5d0807a4c041e4af425a793e765632dd62ed73e8
- Runner p2_mineru_standard_cuda, MinerU hybrid standard tier
- MinerU environment CPython 3.12.10, torch 2.11.0+cu128, torchvision 0.26.0+cu128, onnxruntime-gpu 1.23.2, MinerU 4.2.2
- Dev environment CPython 3.12.10, PyMuPDF 2.1, psutil 7.2.2, PyYAML 6.0.2. The required package files were reused from the source dev environment to avoid unpinned downloads.
- The complete b10000 folder and existing MinerU model caches were copied and checked against source SHA-256. MinerU used the local model source and Hugging Face offline mode.

**Verdict** not reproduced byte for byte (9 of 44 inputs differ). Headline 6.676 vs 5.199 s/page (+28.4%). 44/44 completed, 35/44 byte-identical, 24 with a speed change greater than 20%.

The source reported 0.8229 accuracy. The nine markdown differences had similarity ratios from 0.994659 to 0.999961. This reproduction compares the emitted artifacts and does not rerun the scoring pipeline.

The runner reports conversion seconds divided by page count and excludes model loading. Each table mean gives each input equal weight. The published 5.199 s/page uses the 29 completed multi-page Tier A and B inputs. The overall row below includes Tier C. Peak VRAM is the maximum per-run device-wide delta above its own settled baseline.

The cached implementation digest resolves to the CRLF files before source commit 869c0ff, which changed only the Docling branch of the shared worker. The copied MinerU branch and runner settings were used unchanged. All 44 source PDFs matched the cached input hashes.

## Timing and output summary

| Cohort | Completed now / source | Identical | Mean now s/page | Mean source s/page | Slowest now (s/page) | Slowest source (s/page) | Peak now +MiB | Peak source +MiB |
| --- | ---: | ---: | ---: | ---: | --- | --- | ---: | ---: |
| A | 24/24 | 19 | 7.415 | 5.697 | A03 (30.161) | A07 (24.655) | 5128 | 5197 |
| B | 5/5 | 1 | 3.129 | 2.804 | B03 (4.888) | B03 (4.221) | 5289 | 5128 |
| C | 15/15 | 15 | 12.691 | 12.104 | C02 (24.279) | C14 (21.534) | 4517 | 4502 |
| Headline A+B | 29/29 | 20 | 6.676 | 5.199 | A03 (30.161) | A07 (24.655) | 5289 | 5197 |
| Overall A+B+C | 44/44 | 35 | 8.726 | 7.553 | A03 (30.161) | A07 (24.655) | 5289 | 5197 |

## Per-input results

Identical requires byte equality for raw markdown, middle JSON, and structured content. Similarity is difflib's ratio on the raw markdown. Speed change is relative to the source.

| ID | Input | Tier | Pages | Now s/page | Source s/page | Speed change | Identical | Similarity |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- | ---: |
| A01 | corpus/synthetic/build/doc1_onecol__native.pdf | A | 3 | 22.819 | 6.823 | +234.4% | yes | 1.000000 |
| A02 | corpus/synthetic/build/doc1_onecol__onecol.pdf | A | 3 | 20.172 | 16.035 | +25.8% | yes | 1.000000 |
| A03 | corpus/synthetic/build/doc1_onecol__twocol.pdf | A | 2 | 30.161 | 11.193 | +169.5% | yes | 1.000000 |
| A04 | corpus/synthetic/build/doc1_onecol__achemso.pdf | A | 5 | 8.899 | 3.696 | +140.8% | yes | 1.000000 |
| A05 | corpus/synthetic/build/doc1_onecol__elsarticle.pdf | A | 4 | 5.936 | 3.869 | +53.4% | yes | 1.000000 |
| A06 | corpus/synthetic/build/doc1_onecol__revtex.pdf | A | 3 | 8.107 | 6.527 | +24.2% | yes | 1.000000 |
| A07 | corpus/synthetic/build/doc1_onecol__ieeetran.pdf | A | 2 | 11.880 | 24.655 | -51.8% | no | 0.999843 |
| A08 | corpus/synthetic/build/doc2_twocol__native.pdf | A | 2 | 11.385 | 13.213 | -13.8% | yes | 1.000000 |
| A09 | corpus/synthetic/build/doc2_twocol__onecol.pdf | A | 4 | 4.287 | 3.839 | +11.7% | no | 0.998783 |
| A10 | corpus/synthetic/build/doc2_twocol__twocol.pdf | A | 3 | 6.897 | 4.327 | +59.4% | yes | 1.000000 |
| A11 | corpus/synthetic/build/doc2_twocol__achemso.pdf | A | 7 | 3.686 | 3.652 | +1.0% | no | 0.999949 |
| A12 | corpus/synthetic/build/doc2_twocol__elsarticle.pdf | A | 6 | 4.946 | 3.090 | +60.0% | yes | 1.000000 |
| A13 | corpus/synthetic/build/doc2_twocol__revtex.pdf | A | 3 | 9.635 | 7.990 | +20.6% | yes | 1.000000 |
| A14 | corpus/synthetic/build/doc2_twocol__ieeetran.pdf | A | 3 | 5.960 | 7.659 | -22.2% | no | 0.998630 |
| A15 | corpus/synthetic/build/doc3_threecol__native.pdf | A | 2 | 3.540 | 3.458 | +2.4% | yes | 1.000000 |
| A16 | corpus/synthetic/build/doc3_threecol__onecol.pdf | A | 3 | 2.184 | 1.859 | +17.5% | yes | 1.000000 |
| A17 | corpus/synthetic/build/doc3_threecol__twocol.pdf | A | 3 | 2.285 | 1.869 | +22.2% | yes | 1.000000 |
| A18 | corpus/synthetic/build/doc3_threecol__threecol.pdf | A | 3 | 2.284 | 1.918 | +19.1% | yes | 1.000000 |
| A19 | corpus/synthetic/build/doc3_threecol__achemso.pdf | A | 4 | 1.897 | 1.596 | +18.9% | yes | 1.000000 |
| A20 | corpus/synthetic/build/doc3_threecol__elsarticle.pdf | A | 4 | 1.878 | 1.381 | +36.0% | yes | 1.000000 |
| A21 | corpus/synthetic/build/doc3_threecol__revtex.pdf | A | 3 | 2.228 | 1.897 | +17.5% | yes | 1.000000 |
| A22 | corpus/synthetic/build/doc3_threecol__ieeetran.pdf | A | 3 | 2.275 | 1.876 | +21.3% | no | 0.999798 |
| A23 | corpus/synthetic/build/doc4_rotated__native.pdf | A | 6 | 2.584 | 2.259 | +14.4% | yes | 1.000000 |
| A24 | corpus/synthetic/build/doc4_rotated__onecol.pdf | A | 6 | 2.029 | 2.059 | -1.5% | yes | 1.000000 |
| B01 | corpus/real/2007.06436v3/paper.pdf | B | 19 | 2.331 | 2.234 | +4.3% | no | 0.999885 |
| B02 | corpus/real/2601.02294v1/paper.pdf | B | 11 | 3.190 | 2.884 | +10.6% | no | 0.999961 |
| B03 | corpus/real/2607.00981v1/paper.pdf | B | 29 | 4.888 | 4.221 | +15.8% | no | 0.994659 |
| B04 | corpus/real/2602.07317v1/paper.pdf | B | 20 | 2.783 | 2.244 | +24.0% | yes | 1.000000 |
| B05 | corpus/real/1705.01804v2/paper.pdf | B | 20 | 2.451 | 2.437 | +0.6% | no | 0.999536 |
| C01 | .tmp/tier_c_pages/Ahmed2025_QuadrupleHBondDFTBenchmark_RSC_p2.pdf | C | 1 | 19.497 | 14.824 | +31.5% | yes | 1.000000 |
| C02 | .tmp/tier_c_pages/Ahmed2025_QuadrupleHBondDFTBenchmark_RSC_p6.pdf | C | 1 | 24.279 | 20.190 | +20.3% | yes | 1.000000 |
| C03 | .tmp/tier_c_pages/Ahmed2025_QuadrupleHBondDFTBenchmark_RSC_p3.pdf | C | 1 | 9.838 | 17.210 | -42.8% | yes | 1.000000 |
| C04 | .tmp/tier_c_pages/Fishman2026_LNOArbitraryOrderCC_ACS_p3.pdf | C | 1 | 5.211 | 4.463 | +16.8% | yes | 1.000000 |
| C05 | .tmp/tier_c_pages/Fishman2026_LNOArbitraryOrderCC_ACS_p5.pdf | C | 1 | 8.327 | 9.783 | -14.9% | yes | 1.000000 |
| C06 | .tmp/tier_c_pages/Fishman2026_LNOArbitraryOrderCC_ACS_p11.pdf | C | 1 | 5.507 | 8.661 | -36.4% | yes | 1.000000 |
| C07 | .tmp/tier_c_pages/Thompson2022_LAMMPS_Elsevier_p26.pdf | C | 1 | 6.323 | 6.167 | +2.5% | yes | 1.000000 |
| C08 | .tmp/tier_c_pages/Thompson2022_LAMMPS_Elsevier_p19.pdf | C | 1 | 5.366 | 5.035 | +6.6% | yes | 1.000000 |
| C09 | .tmp/tier_c_pages/Thompson2022_LAMMPS_Elsevier_p4.pdf | C | 1 | 4.522 | 3.516 | +28.6% | yes | 1.000000 |
| C10 | .tmp/tier_c_pages/Meng2023_ChimeraXStructureBuilding_Wiley_p12.pdf | C | 1 | 20.434 | 15.637 | +30.7% | yes | 1.000000 |
| C11 | .tmp/tier_c_pages/Meng2023_ChimeraXStructureBuilding_Wiley_p2.pdf | C | 1 | 20.701 | 15.915 | +30.1% | yes | 1.000000 |
| C12 | .tmp/tier_c_pages/Meng2023_ChimeraXStructureBuilding_Wiley_p5.pdf | C | 1 | 10.973 | 15.655 | -29.9% | yes | 1.000000 |
| C13 | .tmp/tier_c_pages/Baschetti2024_DeepCalibrationRandomGrids_TandF_p5.pdf | C | 1 | 20.923 | 15.556 | +34.5% | yes | 1.000000 |
| C14 | .tmp/tier_c_pages/Baschetti2024_DeepCalibrationRandomGrids_TandF_p24.pdf | C | 1 | 20.082 | 21.534 | -6.7% | yes | 1.000000 |
| C15 | .tmp/tier_c_pages/Baschetti2024_DeepCalibrationRandomGrids_TandF_p2.pdf | C | 1 | 8.378 | 7.415 | +13.0% | yes | 1.000000 |

## Output differences

First differing markdown lines are identified by their 1-based positions and hashes to keep PDF-derived text out of the report.

- A07 markdown.md, middle_json.json, structured_content.json. Markdown ratio 0.999843. First difference {"kind": "replace", "old_range": [75, 75], "new_range": [75, 75], "old_line_sha256": "226d5bf859f32b85119a5f760953daf16b3ba31c4f08a9f003a9634b066a9f3f", "new_line_sha256": "abbaf385b1cd87cc9e45b2c1472f5db83f0b328f1240db77df34e2b8c97fbe7c"}.
- A09 markdown.md, middle_json.json, structured_content.json. Markdown ratio 0.998783. First difference {"kind": "replace", "old_range": [185, 185], "new_range": [185, 185], "old_line_sha256": "35d470fba85a1e158040ccfbcfc1fc42aa3695909d5f0dfab16f1f74caa5c6e7", "new_line_sha256": "ebef35e09b08746517d4f09f54390c4f76cd2bf18879fbfad89b72ac2a7e291c"}.
- A11 markdown.md, middle_json.json, structured_content.json. Markdown ratio 0.999949. First difference {"kind": "replace", "old_range": [165, 165], "new_range": [165, 165], "old_line_sha256": "57ea1ea47157adc2b3662a48033fd08c46d01b3078658c01cbb9b7789530a0b1", "new_line_sha256": "fa37fcc28ddb2a4dc837dc55c369f6647f598139db551fd74ec957e38f1d5b8d"}.
- A14 markdown.md, middle_json.json, structured_content.json. Markdown ratio 0.998630. First difference {"kind": "replace", "old_range": [135, 135], "new_range": [135, 135], "old_line_sha256": "96fa10b28f3610ac7249dd502a9e1a653f3fd7ed2fd3a99eac8b7e5b0e43803d", "new_line_sha256": "a27247e7534a8ad18648cde3958dac30b418d7ff904140cfeb7bbd9c30a94f4d"}.
- A22 markdown.md, middle_json.json, structured_content.json. Markdown ratio 0.999798. First difference {"kind": "replace", "old_range": [23, 23], "new_range": [23, 23], "old_line_sha256": "fd0838b6ee08ffb473a9839fe3161b8fb3b17d69a75475bfdbb84a0a21947940", "new_line_sha256": "47b49e5fac2eab93a469e495ca9264800cdfdd4693919a4f32e78c12244b447a"}.
- B01 markdown.md, middle_json.json, structured_content.json. Markdown ratio 0.999885. First difference {"kind": "replace", "old_range": [350, 350], "new_range": [350, 350], "old_line_sha256": "109e97525f54779513dc5c43090fc7cc9532ce3aca713b4c7d3234f6bb9a1db4", "new_line_sha256": "7b7dce5ff342b4eead8c1347488fd087ca55785427e7f14fe7c88a99dcf789f0"}.
- B02 markdown.md, middle_json.json, structured_content.json. Markdown ratio 0.999961. First difference {"kind": "replace", "old_range": [83, 83], "new_range": [83, 83], "old_line_sha256": "c4e9d30084cc7f887db3900fd788a9ccffae6541cc3ccb4e13da385b0d17409d", "new_line_sha256": "233acc8a086b5b1c6ec8dc0da8e215b66ad835b5ca780095412a5f302e8e3385"}.
- B03 markdown.md, middle_json.json, structured_content.json. Markdown ratio 0.994659. First difference {"kind": "replace", "old_range": [127, 127], "new_range": [127, 127], "old_line_sha256": "36d37ee9927be8c17fc6306647d63152de02172c7567f1836de33ba3b5d438b6", "new_line_sha256": "20a587e2c5118163d6e0741337529c2a338b483c92922720dcfd28add4d360bc"}.
- B05 markdown.md, middle_json.json, structured_content.json. Markdown ratio 0.999536. First difference {"kind": "replace", "old_range": [125, 125], "new_range": [125, 125], "old_line_sha256": "279dd87300651ca9ee25d41842d8b0944d3d86ee1c32394240692417087a9746", "new_line_sha256": "a297ca34bd0d2e9bbc74621802565e2b4b185dc729c6b5dad1c6f924c7954aa5"}.

## Speed changes greater than 20%

- A01 corpus/synthetic/build/doc1_onecol__native.pdf (+234.4%, 22.819 vs 6.823 s/page).
- A02 corpus/synthetic/build/doc1_onecol__onecol.pdf (+25.8%, 20.172 vs 16.035 s/page).
- A03 corpus/synthetic/build/doc1_onecol__twocol.pdf (+169.5%, 30.161 vs 11.193 s/page).
- A04 corpus/synthetic/build/doc1_onecol__achemso.pdf (+140.8%, 8.899 vs 3.696 s/page).
- A05 corpus/synthetic/build/doc1_onecol__elsarticle.pdf (+53.4%, 5.936 vs 3.869 s/page).
- A06 corpus/synthetic/build/doc1_onecol__revtex.pdf (+24.2%, 8.107 vs 6.527 s/page).
- A07 corpus/synthetic/build/doc1_onecol__ieeetran.pdf (-51.8%, 11.880 vs 24.655 s/page).
- A10 corpus/synthetic/build/doc2_twocol__twocol.pdf (+59.4%, 6.897 vs 4.327 s/page).
- A12 corpus/synthetic/build/doc2_twocol__elsarticle.pdf (+60.0%, 4.946 vs 3.090 s/page).
- A13 corpus/synthetic/build/doc2_twocol__revtex.pdf (+20.6%, 9.635 vs 7.990 s/page).
- A14 corpus/synthetic/build/doc2_twocol__ieeetran.pdf (-22.2%, 5.960 vs 7.659 s/page).
- A17 corpus/synthetic/build/doc3_threecol__twocol.pdf (+22.2%, 2.285 vs 1.869 s/page).
- A20 corpus/synthetic/build/doc3_threecol__elsarticle.pdf (+36.0%, 1.878 vs 1.381 s/page).
- A22 corpus/synthetic/build/doc3_threecol__ieeetran.pdf (+21.3%, 2.275 vs 1.876 s/page).
- B04 corpus/real/2602.07317v1/paper.pdf (+24.0%, 2.783 vs 2.244 s/page).
- C01 .tmp/tier_c_pages/Ahmed2025_QuadrupleHBondDFTBenchmark_RSC_p2.pdf (+31.5%, 19.497 vs 14.824 s/page).
- C02 .tmp/tier_c_pages/Ahmed2025_QuadrupleHBondDFTBenchmark_RSC_p6.pdf (+20.3%, 24.279 vs 20.190 s/page).
- C03 .tmp/tier_c_pages/Ahmed2025_QuadrupleHBondDFTBenchmark_RSC_p3.pdf (-42.8%, 9.838 vs 17.210 s/page).
- C06 .tmp/tier_c_pages/Fishman2026_LNOArbitraryOrderCC_ACS_p11.pdf (-36.4%, 5.507 vs 8.661 s/page).
- C09 .tmp/tier_c_pages/Thompson2022_LAMMPS_Elsevier_p4.pdf (+28.6%, 4.522 vs 3.516 s/page).
- C10 .tmp/tier_c_pages/Meng2023_ChimeraXStructureBuilding_Wiley_p12.pdf (+30.7%, 20.434 vs 15.637 s/page).
- C11 .tmp/tier_c_pages/Meng2023_ChimeraXStructureBuilding_Wiley_p2.pdf (+30.1%, 20.701 vs 15.915 s/page).
- C12 .tmp/tier_c_pages/Meng2023_ChimeraXStructureBuilding_Wiley_p5.pdf (-29.9%, 10.973 vs 15.655 s/page).
- C13 .tmp/tier_c_pages/Baschetti2024_DeepCalibrationRandomGrids_TandF_p5.pdf (+34.5%, 20.923 vs 15.556 s/page).

## Warm-start check

Input A01 took 14.275 s/page when rerun after all 44 inputs, versus 22.819 on its first run and 6.823 in the source cache. The rerun loaded a fresh server and models in 14.144 s. System or filesystem caching could have helped.

Byte-identical to first run for markdown.md, middle_json.json, structured_content.json. Byte-identical to source for markdown.md, middle_json.json, structured_content.json.

## Speed-gap diagnosis

- The three inputs run inside the Codex job averaged 24.384 vs 11.351 s/page on the same PDFs (+114.8%). The 41 detached inputs averaged 7.581 vs 7.275 (+4.2%). The 26 detached headline inputs averaged 4.633 vs 4.489 (+3.2%). The first three account for about 91% of the aggregate headline gap. Launch context, early-run cache state and batching are confounded. The warm-start check narrowed the gap for A01 but remained slower than source.
- Model loading averaged 34.772 vs 11.114 s for inputs 1 through 3 and 15.016 vs 10.455 s for the detached set. The recorded headline excludes these load intervals. Recorded warmup was zero and the native server was recreated per input.
- Both runs recorded RTX 5060 Ti, NVIDIA 617.14, CUDA runtime 12.8, CUDA execution provider, and the same CPU and RAM. The Windows build was 26300 in the reproduction and 26200 in the source. Average settled baseline VRAM was 2,296 vs 2,492 MiB. The device-wide VRAM measurements can include desktop activity. Clock, power and host contention were not captured comparably.
- Package versions in run.json matched for MinerU, torch and ONNX Runtime GPU. llama.cpp b10000 (47a39665e), CUDA 13.3 server runtime, 99 GPU layers, one slot, 16,384 context and the remaining inference flags matched. The absolute model paths and ephemeral loopback ports differed. Input hashes and the input order matched. This batch crossed a launcher boundary after input 3 and reran input 1 at the end.
- The CUDA environment overrides are documented in SOURCE.md. The reproduction pointed caches at mineru_setup, used MINERU_MODEL_SOURCE=local and HF_HUB_OFFLINE=1, and set TRANSFORMERS_OFFLINE=1 for the detached portion. The source cache configuration selected Hugging Face. The run logs do not capture the full inherited environment.

The timing comparison uses each input's recorded conversion time divided by its page count. The headline follows D-050 in the source results/summary.md and the eligibility filter in scripts/score_documents.py.
