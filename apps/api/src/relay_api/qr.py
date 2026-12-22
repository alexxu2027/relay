"""A small QR code writer (ISO 18004): bytes only, medium error correction, versions 1 to 10.
Enough for one address of up to 213 characters, and saves a dependency."""

from __future__ import annotations

from markupsafe import Markup

# version: (error correction bytes per block, [(blocks, data bytes per block)...], alignment centres)
_V = {
    1: (10, [(1, 16)], []), 2: (16, [(1, 28)], [6, 18]), 3: (26, [(1, 44)], [6, 22]), 4: (18, [(2, 32)], [6, 26]),
    5: (24, [(2, 43)], [6, 30]), 6: (16, [(4, 27)], [6, 34]), 7: (18, [(4, 31)], [6, 22, 38]),
    8: (22, [(2, 38), (2, 39)], [6, 24, 42]), 9: (22, [(3, 36), (2, 37)], [6, 26, 46]), 10: (26, [(4, 43), (1, 44)], [6, 28, 50]),
}
_MASKS = [
    lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0, lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0, lambda r, c: r * c % 2 + r * c % 3 == 0,
    lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0, lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0,
]

_EXP, _LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i], _LOG[_x] = _x, _i
    _x = (_x << 1) ^ (0x11D if _x & 0x80 else 0)
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a: int, b: int) -> int:
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _correction(data: list[int], n: int) -> list[int]:
    gen = [1]
    for i in range(n):
        gen = [(gen[j] if j < len(gen) else 0) ^ (_mul(gen[j - 1], _EXP[i]) if j else 0) for j in range(len(gen) + 1)]
    rem = data + [0] * n
    for i in range(len(data)):
        lead = rem[i]
        for j, g in enumerate(gen):
            rem[i + j] ^= _mul(g, lead)
    return rem[len(data):]


def _codewords(data: bytes, version: int) -> list[int]:
    ec, groups, _ = _V[version]
    size = sum(n * k for n, k in groups)
    count_bits = 8 if version < 10 else 16
    bits = "0100" + f"{len(data):0{count_bits}b}" + "".join(f"{b:08b}" for b in data)
    bits += "0" * min(4, size * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    words += [(0xEC, 0x11)[i % 2] for i in range(size - len(words))]
    blocks, at = [], 0
    for n, k in groups:
        for _ in range(n):
            blocks.append(words[at:at + k])
            at += k
    fixes = [_correction(b, ec) for b in blocks]
    return [b[i] for i in range(max(map(len, blocks))) for b in blocks if i < len(b)] + [f[i] for i in range(ec) for f in fixes]


def _check_bits(value: int, poly: int, extra: int) -> int:
    rem = value << extra
    for i in range(value.bit_length() + extra - 1, extra - 1, -1):
        if rem >> i & 1:
            rem ^= poly << (i - extra)
    return value << extra | rem


def _penalty(m: list[list[int]]) -> int:
    n, score = len(m), 0
    for lines in (m, list(zip(*m))):
        for line in lines:
            s = "".join(map(str, line))
            run = 1
            for a, b in zip(s, s[1:] + "x"):
                if a == b:
                    run += 1
                else:
                    score += run - 2 if run >= 5 else 0
                    run = 1
            for i in range(n - 10):
                score += 40 if s[i:i + 11] in ("10111010000", "00001011101") else 0
    score += 3 * sum(m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1] for r in range(n - 1) for c in range(n - 1))
    dark = sum(map(sum, m)) * 100 / (n * n)
    return score + int(abs(dark - 50) // 5) * 10


def matrix(text: str) -> list[list[int]]:
    """Rows of 0 and 1 (1 is dark), without the white border."""
    data = text.encode()
    version = next((v for v, (_, g, _a) in _V.items() if len(data) + (2 if v < 10 else 3) <= sum(n * k for n, k in g)), None)
    if version is None:
        raise ValueError("too long for a QR code")
    n = 17 + 4 * version
    grid: list[list[int | None]] = [[None] * n for _ in range(n)]

    def square(r0: int, c0: int, size: int, dark) -> None:
        for r in range(size):
            for c in range(size):
                if 0 <= r0 + r < n and 0 <= c0 + c < n:
                    grid[r0 + r][c0 + c] = int(dark(max(abs(r - size // 2), abs(c - size // 2))))

    for r, c in ((-1, -1), (-1, n - 8), (n - 8, -1)):  # the three corner squares and their white edge
        square(r, c, 9, lambda d: d in (0, 1, 3))
    centres = _V[version][2]
    for r in centres:
        for c in centres:
            if grid[r][c] is None:
                square(r - 2, c - 2, 5, lambda d: d != 1)
    for i in range(8, n - 8):
        grid[6][i] = grid[i][6] = 1 - i % 2
    # Hold the places of the format and version bits, which are filled in below.
    fmt = ([(8, i) for i in (0, 1, 2, 3, 4, 5, 7, 8)] + [(i, 8) for i in (7, 5, 4, 3, 2, 1, 0)],
           [(n - 1 - i, 8) for i in range(7)] + [(8, n - 8 + i) for i in range(8)])
    for r, c in fmt[0] + fmt[1]:
        grid[r][c] = 0
    grid[n - 8][8] = 1
    if version >= 7:
        info = _check_bits(version, 0x1F25, 12)
        for i in range(18):
            grid[i // 3][n - 11 + i % 3] = grid[n - 11 + i % 3][i // 3] = info >> i & 1

    bits = "".join(f"{w:08b}" for w in _codewords(data, version))
    spots, up = [], True
    for right in [c for c in range(n - 1, 0, -2) if c > 6] + [5, 3, 1]:
        for r in range(n - 1, -1, -1) if up else range(n):
            spots += [(r, c) for c in (right, right - 1) if grid[r][c] is None]
        up = not up
    best = None
    for k, mask in enumerate(_MASKS):
        m = [list(row) for row in grid]
        for i, (r, c) in enumerate(spots):
            m[r][c] = int(i < len(bits) and bits[i] == "1") ^ int(mask(r, c))
        word = f"{(_check_bits(k, 0x537, 10) if k else 0) ^ 0x5412:015b}"  # level M is 00
        for places in fmt:
            for (r, c), b in zip(places, word):
                m[r][c] = int(b)
        score = _penalty(m)
        if best is None or score < best[0]:
            best = (score, m)
    return best[1]


def svg(text: str) -> Markup:
    """Always dark on white, also when the page is dark: many phones can't read it the other way."""
    m = matrix(text)
    size = len(m) + 8
    path = "".join(f"M{c + 4} {r + 4}h1v1h-1z" for r, row in enumerate(m) for c, on in enumerate(row) if on)
    return Markup(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" width="220" height="220" role="img" '
        f'aria-label="QR code for your authenticator app" shape-rendering="crispEdges">'
        f'<rect width="{size}" height="{size}" fill="#fff"/><path d="{path}" fill="#000"/></svg>'
    )
