"""Transparent-background detection: estimate edge color, flood-fill
remove background, second-pass clear enclosed bg-like regions."""

from __future__ import annotations

from collections import deque

from PIL import Image, ImageChops, ImageFilter


# ---------------------------------------------------------------------------
# Background removal (used by both commands)
# ---------------------------------------------------------------------------


def _estimate_background_color(image: Image.Image) -> tuple[int, int, int]:
    rgba = image.convert("RGBA")
    width, height = rgba.size
    pixels = rgba.load()

    edge_pixels: list[tuple[int, int, int]] = []
    for x in range(width):
        for y in (0, height - 1):
            r, g, b, a = pixels[x, y]
            if a > 10:
                edge_pixels.append((r, g, b))
    for y in range(1, max(1, height - 1)):
        for x in (0, width - 1):
            r, g, b, a = pixels[x, y]
            if a > 10:
                edge_pixels.append((r, g, b))

    if not edge_pixels:
        return (255, 255, 255)

    bucket_size = 16
    buckets: dict[tuple[int, int, int], list[tuple[int, int, int]]] = {}
    for rgb in edge_pixels:
        key = (rgb[0] // bucket_size, rgb[1] // bucket_size, rgb[2] // bucket_size)
        buckets.setdefault(key, []).append(rgb)

    dominant_bucket = max(buckets.values(), key=len)
    count = len(dominant_bucket)
    avg_r = sum(rgb[0] for rgb in dominant_bucket) // count
    avg_g = sum(rgb[1] for rgb in dominant_bucket) // count
    avg_b = sum(rgb[2] for rgb in dominant_bucket) // count
    return (avg_r, avg_g, avg_b)


def _auto_remove_background(
    image: Image.Image, color_threshold: int = 52, soft_edge_radius: float = 1.2
) -> Image.Image:
    rgba = image.convert("RGBA")
    width, height = rgba.size
    pixels = rgba.load()
    bg = _estimate_background_color(rgba)
    threshold_sq = color_threshold * color_threshold

    is_bg_like = [[False] * width for _ in range(height)]
    for y in range(height):
        for x in range(width):
            r, g, b, a = pixels[x, y]
            if a <= 20:
                is_bg_like[y][x] = True
                continue
            distance_sq = (r - bg[0]) ** 2 + (g - bg[1]) ** 2 + (b - bg[2]) ** 2
            if distance_sq <= threshold_sq:
                is_bg_like[y][x] = True

    connected_bg = [[False] * width for _ in range(height)]
    queue: deque[tuple[int, int]] = deque()

    for x in range(width):
        for y in (0, height - 1):
            if is_bg_like[y][x] and not connected_bg[y][x]:
                connected_bg[y][x] = True
                queue.append((x, y))
    for y in range(height):
        for x in (0, width - 1):
            if is_bg_like[y][x] and not connected_bg[y][x]:
                connected_bg[y][x] = True
                queue.append((x, y))

    while queue:
        x, y = queue.popleft()
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if nx < 0 or nx >= width or ny < 0 or ny >= height:
                continue
            if connected_bg[ny][nx] or not is_bg_like[ny][nx]:
                continue
            connected_bg[ny][nx] = True
            queue.append((nx, ny))

    # Second pass: also clear bg-like regions enclosed by foreground geometry
    # (e.g. holes inside outline-style logos). The edge-flood above only reaches
    # bg pixels connected to the image border.
    for y in range(height):
        for x in range(width):
            if is_bg_like[y][x] and not connected_bg[y][x]:
                connected_bg[y][x] = True

    foreground_mask = Image.new("L", (width, height), 0)
    mask_pixels = foreground_mask.load()
    for y in range(height):
        for x in range(width):
            if not connected_bg[y][x]:
                mask_pixels[x, y] = 255

    softened_mask = foreground_mask.filter(ImageFilter.GaussianBlur(radius=soft_edge_radius))
    original_alpha = rgba.split()[3]
    refined_alpha = ImageChops.multiply(original_alpha, softened_mask)
    rgba.putalpha(refined_alpha)
    return rgba
