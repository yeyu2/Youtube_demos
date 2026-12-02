import random


def build_vectors(count: int, dim: int, seed: int) -> list[list[float]]:
    rng = random.Random(seed)
    return [[rng.random() for _ in range(dim)] for _ in range(count)]


def rerank_queries(queries: list[list[float]], docs: list[list[float]], k: int = 5) -> list[list[tuple[float, int]]]:
    """Score every query against every document with pure Python cosine similarity."""
    norms = []
    for doc in docs:
        square = 0.0
        for value in doc:
            square += value * value
        norms.append(square ** 0.5)

    ranked = []
    for query in queries:
        query_square = 0.0
        for value in query:
            query_square += value * value
        query_norm = query_square ** 0.5
        best = []
        for index, doc in enumerate(docs):
            product = 0.0
            for left, right in zip(query, doc):
                product += left * right
            score = product / (query_norm * norms[index])
            if len(best) < k:
                best.append((score, index))
                best.sort()
            elif score > best[0][0]:
                best[0] = (score, index)
                best.sort()
        ranked.append(best)
    return ranked


def main() -> None:
    dim = 768
    docs = build_vectors(2500, dim, seed=7)
    queries = build_vectors(100, dim, seed=11)
    ranked = rerank_queries(queries, docs, k=5)
    print(
        f"{len(queries)} queries x {len(docs)} docs x {dim}d, "
        f"first top index {ranked[0][-1][1]}"
    )


if __name__ == "__main__":
    main()
