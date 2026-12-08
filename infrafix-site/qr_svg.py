"""Zero-dependency pure-Python QR Code (Model 2, Byte mode, ECC-L, V1-V6) SVG generator."""

from __future__ import annotations

import html

# (version, size, [(count_blocks, data_cw_per_block, ecc_cw_per_block)], alignment_coords)
VERSION_SPECS = [
    (1, 21, [(1, 19, 7)], []),
    (2, 25, [(1, 34, 10)], [6, 18]),
    (3, 29, [(1, 55, 15)], [6, 22]),
    (4, 33, [(1, 80, 20)], [6, 26]),
    (5, 37, [(1, 108, 26)], [6, 30]),
    (6, 41, [(2, 68, 18)], [6, 34]),
]

GF_EXP = [0] * 512
GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    GF_EXP[_i] = _x
    GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    GF_EXP[_i] = GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return GF_EXP[GF_LOG[a] + GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = GF_EXP[i]
        next_poly = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= _gf_mul(coef, root)
        poly = next_poly
    return poly


def _rs_encode(data: list[int], ecc_len: int) -> list[int]:
    gen = _rs_generator(ecc_len)
    res = list(data) + [0] * ecc_len
    for i in range(len(data)):
        factor = res[i]
        if factor != 0:
            for j in range(len(gen)):
                res[i + j] ^= _gf_mul(gen[j], factor)
    return res[len(data):]


def _pick_spec(payload_len: int):
    for spec in VERSION_SPECS:
        total_data = sum(cnt * dcw for cnt, dcw, _ in spec[2])
        # Byte mode header = 4 mode bits + 8 len bits = 12 bits -> need ceil((12 + 8*L)/8) = L + 2 bytes
        if payload_len + 2 <= total_data:
            return spec
    raise ValueError("QR payload too long (max 134 bytes for V1-V6 ECC-L)")


def _encode_codewords(raw: bytes, spec) -> list[int]:
    _, _, blocks, _ = spec
    total_data = sum(cnt * dcw for cnt, dcw, _ in blocks)

    bits: list[int] = []

    def push(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push(0b0100, 4)  # Byte mode
    push(len(raw), 8)
    for b in raw:
        push(b, 8)

    cap_bits = total_data * 8
    terminator = min(4, cap_bits - len(bits))
    push(0, terminator)
    while len(bits) % 8 != 0:
        bits.append(0)

    data_cw = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i : i + 8]:
            byte = (byte << 1) | b
        data_cw.append(byte)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(data_cw) < total_data:
        data_cw.append(pad_bytes[pad_idx % 2])
        pad_idx += 1

    data_blocks: list[list[int]] = []
    ecc_blocks: list[list[int]] = []
    offset = 0
    for cnt, dcw, ecw in blocks:
        for _ in range(cnt):
            blk = data_cw[offset : offset + dcw]
            offset += dcw
            data_blocks.append(blk)
            ecc_blocks.append(_rs_encode(blk, ecw))

    interleaved: list[int] = []
    max_d = max(len(b) for b in data_blocks)
    for i in range(max_d):
        for b in data_blocks:
            if i < len(b):
                interleaved.append(b[i])
    max_e = max(len(b) for b in ecc_blocks)
    for i in range(max_e):
        for b in ecc_blocks:
            if i < len(b):
                interleaved.append(b[i])
    return interleaved


def _build_base_matrix(spec) -> tuple[list[list[int | None]], list[list[bool]]]:
    _, n, _, align_coords = spec
    grid: list[list[int | None]] = [[None] * n for _ in range(n)]
    func: list[list[bool]] = [[False] * n for _ in range(n)]

    def set_mod(r: int, c: int, val: int) -> None:
        if 0 <= r < n and 0 <= c < n:
            grid[r][c] = val
            func[r][c] = True

    def place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if not (0 <= r < n and 0 <= c < n):
                    continue
                if dr in (-1, 7) or dc in (-1, 7):
                    set_mod(r, c, 0)
                elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    set_mod(r, c, 1)
                else:
                    set_mod(r, c, 0)

    place_finder(0, 0)
    place_finder(0, n - 7)
    place_finder(n - 7, 0)

    for i in range(8, n - 8):
        val = 1 if i % 2 == 0 else 0
        set_mod(6, i, val)
        set_mod(i, 6, val)

    for r in align_coords:
        for c in align_coords:
            if (r <= 8 and c <= 8) or (r <= 8 and c >= n - 8) or (r >= n - 8 and c <= 8):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = 1 if (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)) else 0
                    set_mod(r + dr, c + dc, val)

    set_mod(n - 8, 8, 1)  # Dark module

    # Reserve format info cells
    for i in range(9):
        if i != 6:
            func[8][i] = True
            func[i][8] = True
    for i in range(n - 8, n):
        func[8][i] = True
    for i in range(n - 7, n):
        func[i][8] = True

    return grid, func


def _place_data(grid: list[list[int | None]], func: list[list[bool]], codewords: list[int]) -> None:
    n = len(grid)
    bits = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            bits.append((cw >> shift) & 1)

    idx = 0
    col = n - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(n - 1, -1, -1) if upward else range(n)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if not func[row][c]:
                    grid[row][c] = bits[idx] if idx < len(bits) else 0
                    idx += 1
        upward = not upward
        col -= 2


def _mask_bit(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _format_bits(mask_id: int) -> int:
    # ECC Level L = 01
    data = (0b01 << 3) | mask_id
    d = data << 10
    gen = 0x537
    for shift in range(4, -1, -1):
        if d & (1 << (shift + 10)):
            d ^= gen << shift
    return ((data << 10) | d) ^ 0x5412


def _apply_format(grid: list[list[int]], mask_id: int) -> None:
    n = len(grid)
    fmt = _format_bits(mask_id)
    bits = [(fmt >> i) & 1 for i in range(14, -1, -1)]

    coords1 = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    coords2 = [
        (n - 1, 8), (n - 2, 8), (n - 3, 8), (n - 4, 8), (n - 5, 8), (n - 6, 8), (n - 7, 8),
        (8, n - 8), (8, n - 7), (8, n - 6), (8, n - 5), (8, n - 4), (8, n - 3), (8, n - 2), (8, n - 1),
    ]
    for idx, (r, c) in enumerate(coords1):
        grid[r][c] = bits[idx]
    for idx, (r, c) in enumerate(coords2):
        grid[r][c] = bits[idx]


def _penalty(grid: list[list[int]]) -> int:
    n = len(grid)
    score = 0
    for r in range(n):
        run_val = grid[r][0]
        run_len = 1
        for c in range(1, n):
            if grid[r][c] == run_val:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_val = grid[r][c]
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
    for c in range(n):
        run_val = grid[0][c]
        run_len = 1
        for r in range(1, n):
            if grid[r][c] == run_val:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_val = grid[r][c]
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
    for r in range(n - 1):
        for c in range(n - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    return score


def make_qr_matrix(text: str) -> list[list[int]]:
    raw = text.encode("utf-8")
    spec = _pick_spec(len(raw))
    codewords = _encode_codewords(raw, spec)
    base, func = _build_base_matrix(spec)
    _place_data(base, func, codewords)

    n = len(base)
    best_grid = None
    best_score = 10**9
    for mask_id in range(8):
        cand = [
            [
                (base[r][c] ^ 1 if (not func[r][c] and _mask_bit(mask_id, r, c)) else (base[r][c] or 0))
                for c in range(n)
            ]
            for r in range(n)
        ]
        _apply_format(cand, mask_id)
        sc = _penalty(cand)
        if sc < best_score:
            best_score = sc
            best_grid = cand
    assert best_grid is not None
    return best_grid


def render_qr_svg(text: str, module_px: int = 4, quiet: int = 3) -> str:
    matrix = make_qr_matrix(text)
    n = len(matrix)
    total = (n + quiet * 2) * module_px
    paths = []
    for r in range(n):
        for c in range(n):
            if matrix[r][c]:
                x = (c + quiet) * module_px
                y = (r + quiet) * module_px
                paths.append(f"M{x},{y}h{module_px}v{module_px}h-{module_px}z")
    d = "".join(paths)
    title = html.escape(text)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="160" height="160" shape-rendering="crispEdges">'
        f'<title>{title}</title>'
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>'
        f'<path d="{d}" fill="#0f172a"/>'
        f"</svg>"
    )
