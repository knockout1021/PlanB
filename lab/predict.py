"""Train models to predict the next R_75 tick move; score them on later, unseen ticks."""
import asyncio
import numpy as np
from differs_bt import fetch

LAGS = 30


async def main():
    prices, _, _ = await fetch()
    p = np.array(prices)
    r = np.diff(p)
    r = r / r.std()
    X = np.lib.stride_tricks.sliding_window_view(r, LAGS)[:-1]
    y = (r[LAGS:] > 0).astype(float)
    cut = int(len(y) * 0.75)
    tr, te, ytr, yte = X[:cut], X[cut:], y[:cut], y[cut:]
    out = {}

    def features(a):
        s = np.sign(a)
        return np.hstack([np.ones((len(a), 1)), a, s, s[:, -1:] * s[:, -10:-1]])

    A, B, w = features(tr), features(te), None
    w = np.zeros(A.shape[1])
    for _ in range(600):
        q = 1 / (1 + np.exp(-A @ w))
        w -= 0.2 * (A.T @ (q - ytr) / len(ytr) + 0.001 * w)
    out["logistic regression"] = (1 / (1 + np.exp(-A @ w)), 1 / (1 + np.exp(-B @ w)))

    rng = np.random.default_rng(1)
    H = 64
    W1, b1 = rng.normal(0, .2, (LAGS, H)), np.zeros(H)
    W2, b2 = rng.normal(0, .2, H), 0.0
    for _ in range(40):
        for k in np.array_split(rng.permutation(len(ytr)), len(ytr) // 256):
            h = np.tanh(tr[k] @ W1 + b1)
            e = (1 / (1 + np.exp(-(h @ W2 + b2))) - ytr[k]) / len(k)
            d = np.outer(e, W2) * (1 - h * h)
            W2 -= .1 * h.T @ e; b2 -= .1 * e.sum()
            W1 -= .1 * tr[k].T @ d; b1 -= .1 * d.sum(0)
    net = lambda a: 1 / (1 + np.exp(-(np.tanh(a @ W1 + b1) @ W2 + b2)))
    out["neural network"] = (net(tr), net(te))

    key = lambda a: ((a[:, -10:] > 0) @ (1 << np.arange(10))).astype(int)
    ups = np.bincount(key(tr), ytr, 1024)
    n = np.bincount(key(tr), minlength=1024)
    table = (ups + 1) / (n + 2)
    out["pattern memory"] = (table[key(tr)], table[key(te)])

    print(f"ticks={len(p)} train={len(ytr)} unseen={len(yte)} need=53.03%")
    for name, (a, b) in out.items():
        acc = lambda q, t: 100 * np.mean((q > .5) == t)
        sure = np.argsort(-np.abs(b - .5))[: len(b) // 10]
        print(f"ROW {name:20s} seen={acc(a, ytr):.2f}% unseen={acc(b, yte):.2f}% "
              f"most_confident_10pct={acc(b[sure], yte[sure]):.2f}%")


asyncio.run(main())
