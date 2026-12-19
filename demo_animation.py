"""Compatibility launcher for the checkout-only GIF showcase."""

from examples.gif_showcase import frame_to_image, main, make_preview

__all__ = ["frame_to_image", "main", "make_preview"]

if __name__ == "__main__":
    raise SystemExit(main())
