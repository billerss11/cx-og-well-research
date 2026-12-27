"""Native raster reads for Gulf bathymetry sources."""

import numpy as np
from rasterio.enums import MaskFlags
from rasterio.windows import Window


FLOAT32_MIN = np.finfo(np.float32).min
def read_cells(raster, rows: np.ndarray, cols: np.ndarray, band: int = 1, *, block_columns: int = 1) -> np.ndarray:
    """Group scattered reads by TIFF block and keep dense windows bounded."""
    out = np.full(rows.shape, np.nan, dtype=np.float32)
    row, col = rows.ravel(), cols.ravel()
    indices = np.flatnonzero((row >= 0) & (row < raster.height) & (col >= 0) & (col < raster.width))
    if not indices.size:
        return out
    flat = out.ravel()
    masked = MaskFlags.per_dataset in raster.mask_flag_enums[band - 1]
    sample_rows, sample_cols = row[indices], col[indices]
    top, left = sample_rows.min(), sample_cols.min()
    height, width = sample_rows.max() - top + 1, sample_cols.max() - left + 1
    if width * height <= min(1024 * 1024, indices.size * 8):
        values = raster.read(band, window=Window(left, top, width, height), masked=masked)
        selected = values[sample_rows - top, sample_cols - left].astype(np.float32)
        flat[indices] = selected.filled(np.nan) if masked else selected
    else:
        block_height, block_width = raster.block_shapes[band - 1]
        block_width *= block_columns
        blocks_per_row = (raster.width + block_width - 1) // block_width
        blocks = sample_rows // block_height * blocks_per_row + sample_cols // block_width
        order = np.argsort(blocks)
        boundaries = np.flatnonzero(np.diff(blocks[order])) + 1
        for group in np.split(indices[order], boundaries):
            top = row[group[0]] // block_height * block_height
            left = col[group[0]] // block_width * block_width
            values = raster.read(band, window=Window(
                left, top, min(block_width, raster.width - left), min(block_height, raster.height - top),
            ), masked=masked)
            selected = values[row[group] - top, col[group] - left].astype(np.float32)
            flat[group] = selected.filled(np.nan) if masked else selected
    invalid = ~np.isfinite(out) | (out == FLOAT32_MIN)
    if raster.nodatavals[band - 1] is not None:
        invalid |= out == raster.nodatavals[band - 1]
    out[invalid] = np.nan
    return out


def pixel_indices(raster, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    col, row = (~raster.transform) * (x, y)
    inside = (0 <= col) & (col < raster.width) & (0 <= row) & (row < raster.height)
    return np.where(inside, row, -1).astype(np.int64), np.where(inside, col, -1).astype(np.int64)
