#!/usr/bin/env python3
"""Prepare fixed artwork and soft color layers from the approved Voice Orb exports.

Requires Pillow for asset preparation only; the Pill reads the checked-in files.
"""
import argparse
import math
from pathlib import Path
from statistics import median

from PIL import Image, ImageFilter


def crop_circle(source, box, radius):
    orb = source.convert("RGBA").crop(box)
    width, height = orb.size
    alpha = Image.new("L", orb.size)
    alpha.putdata([
        round(255 * min(1.0, max(0.0, radius + .5 - math.hypot(x + .5 - width / 2, y + .5 - height / 2))))
        for y in range(height) for x in range(width)
    ])
    orb.putalpha(alpha)
    return orb


def lift_existing_star_peaks(orb):
    """Gently lift existing pinpoints without making a new spot or painting a halo."""
    light = orb.convert("L").load()
    width, height = orb.size
    color = orb.load()
    interior = (min(width, height) * .44) ** 2  # leave the bright circular rim alone
    axes = ((2, 0), (0, 2), (2, 2), (2, -2))
    neighbors = [(dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if dx or dy]
    for y in range(2, height - 2):
        for x in range(2, width - 2):
            if (x + .5 - width / 2) ** 2 + (y + .5 - height / 2) ** 2 > interior:
                continue
            peak = light[x, y]
            if any(light[x + dx, y + dy] > peak for dx, dy in neighbors):
                continue
            # Opposite samples cancel ordinary color gradients. Only lift a
            # local maximum with enough contrast to be an existing speckle.
            surround = median((light[x + dx, y + dy] + light[x - dx, y - dy]) / 2 for dx, dy in axes)
            contrast = peak - surround
            if contrast < 7:
                continue
            amount = min(9, round(contrast * .16))
            red, green, blue, alpha = color[x, y]
            color[x, y] = (min(255, red + round(amount * .83)),
                           min(255, green + round(amount * .79)),
                           min(255, blue + amount), alpha)
    return orb


def read_face(parser, frames, index, box, radius):
    source_frames = sorted(frames.glob("*.png"))
    if len(source_frames) != 60:
        parser.error(f"expected the original 60 frames in {frames}")
    path = source_frames[index]
    with Image.open(path) as frame:
        if frame.size != (360, 360):
            parser.error(f"unexpected frame dimensions: {path.name}")
        return crop_circle(frame, box, radius).resize((96, 96), Image.Resampling.LANCZOS)


def save_cloud(face, output):
    """Soften color only; keep the original circular alpha and remove sharp dots."""
    rgb = face.convert("RGB")
    px = rgb.load()
    center = (face.width - 1) / 2
    r = center - 2
    # Extend the face's edge color before blur, so the original dark backdrop
    # doesn't bleed into the cloud along the circular mask.
    for y in range(rgb.height):
        for x in range(rgb.width):
            dx, dy = x - center, y - center
            d = math.hypot(dx, dy)
            if d > r:
                px[x, y] = px[round(center + dx * r / d), round(center + dy * r / d)]
    cloud = rgb.filter(ImageFilter.GaussianBlur(5)).convert("RGBA")
    cloud.putalpha(face.getchannel("A"))
    cloud.save(output, lossless=True, method=6)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("still", type=Path, help="the approved felix-orb.png export")
    parser.add_argument("frames", type=Path, help="the approved motion-frames-felix directory")
    parser.add_argument("--listening-frames", type=Path, help="the approved motion-frames-user directory")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "ui/pill")
    args = parser.parse_args()

    with Image.open(args.still) as original:
        if original.size != (156, 158):
            parser.error("unexpected still export dimensions")
        still = crop_circle(original, (0, 1, 156, 157), 77.1)
        lift_existing_star_peaks(still).save(args.output / "orb-felix.png")
    save_cloud(read_face(parser, args.frames, 24, (126, 128, 233, 235), 53.15),
               args.output / "orb-felix-cloud.webp")
    if args.listening_frames:
        # Crop inside the original face; its simulated halo must not ship in the art.
        box = (128, 130, 230, 232)
        read_face(parser, args.listening_frames, 0, box, 50.7).save(args.output / "orb-listening.png")
        save_cloud(read_face(parser, args.listening_frames, 33, box, 50.7),
                   args.output / "orb-listening-cloud.webp")


if __name__ == "__main__":
    main()
