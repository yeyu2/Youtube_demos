# This Agent Skill Ported One Python Function to Rust (23x)

`rag_eval.py` scores 100 query embeddings against 2,500 chunk embeddings, 768 dimensions, with a pure Python cosine loop. One query is about 40ms. The full question set is the slow part.

The tool that finds that function and ports it is [`EL4CTEO/fast-anything`](https://github.com/EL4CTEO/fast-anything) (MIT). These numbers were measured on one Mac with v0.8.0. A later run of the same check prints slightly different times.

## Measured

| Run | Result |
| :--- | :--- |
| `python3 rag_eval.py` | prints `first top index 1864` |
| `fast-anything scan -- python3 rag_eval.py` | `rerank_queries` 97.6%, `port it`. `build_vectors` skipped because it uses `random`. |
| `fast-anything verify rag_eval.py:rerank_queries` | 18/18 calls. 3967ms to 93ms per call, 43×. |
| `fast-anything bench` | Full script 4.07s to 179ms, 23×, median of 5 interleaved runs. |

The end-to-end number is lower than the function number because every run rebuilds the vectors in Python. The script prints the top index and does not print its own timer, so the Python run and the Rust run show the same line.

## Run it

```bash
cd fast-anything-rag-eval
python3 rag_eval.py
fast-anything scan -- python3 rag_eval.py
fast-anything port rag_eval.py:rerank_queries
fast-anything verify rag_eval.py:rerank_queries
fast-anything enable rag_eval.py:rerank_queries
fast-anything bench
```

`fast-anything port` writes `.fast/`, including the recorded vectors. Keep that folder out of git.
