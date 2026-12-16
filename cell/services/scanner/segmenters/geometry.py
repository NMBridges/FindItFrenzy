from __future__ import annotations

import cv2
import numpy as np

MASK_EPSILON = 0.004
MASK_POINTS = 64


def empty_detection(classes: list[str]) -> dict:
    return {"hit": False, "mask": [], "cls": classes[0] if classes else "", "conf": 0}


def outline(points: np.ndarray) -> list:
    if len(points) < 3:
        return []
    contour = np.asarray(points, dtype=np.float32).reshape(-1, 1, 2)
    simplified = cv2.approxPolyDP(contour, MASK_EPSILON, True).reshape(-1, 2)
    if len(simplified) < 3:
        simplified = np.asarray(points, dtype=np.float32)
    if len(simplified) > MASK_POINTS:
        step = int(np.ceil(len(simplified) / MASK_POINTS))
        simplified = simplified[::step]
    return [[round(float(x), 4), round(float(y), 4)] for x, y in simplified]


def outline_mask(mask: np.ndarray) -> list:
    """Normalized polygon for a binary mask, same point format as YOLOE's xyn masks."""
    binary = np.squeeze(np.asarray(mask))
    if binary.ndim != 2:
        return []
    image = np.ascontiguousarray((binary > 0.5).astype(np.uint8))
    if int(image.max()) == 0:
        return []
    contours, _ = cv2.findContours(image, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return []
    contour = max(contours, key=cv2.contourArea)
    height, width = image.shape[:2]
    points = contour.reshape(-1, 2).astype(np.float32)
    points[:, 0] /= max(width, 1)
    points[:, 1] /= max(height, 1)
    return outline(points)
