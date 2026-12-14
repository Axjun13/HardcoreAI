# Benchmark corpus

Vendor PDFs used by `tests/eval/run_retrieval_eval.py`. They are not committed.
Each gold set lists the files it needs, their SHA-256, and where to download them.

| Gold set | File | Source |
| --- | --- | --- |
| `retrieval/stm32f1_gold.json` | `stm32f103c8.pdf` (DS5319 Rev 20) | https://www.st.com/resource/en/datasheet/stm32f103c8.pdf |

A different revision changes page numbers, so the runner refuses a file whose
SHA-256 does not match the gold set.
