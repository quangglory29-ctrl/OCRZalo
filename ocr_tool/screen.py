"""Tìm màn hình sáng bằng hình học, không dùng model AI."""
import cv2
import numpy as np
from PIL import Image


def ordered_corners(points):
    points = np.asarray(points, dtype=np.float32).reshape(4, 2)
    # Sắp quanh tâm rồi chọn góc trên trái, tránh trùng góc ở hình thoi.
    center = points.mean(axis=0)
    angles = np.arctan2(points[:, 1] - center[1], points[:, 0] - center[0])
    points = points[np.argsort(angles)]
    return np.roll(points, -np.argmin(points.sum(axis=1)), axis=0)


def extract_screen(source):
    """Trả (ảnh đã nắn, bốn góc); không chắc thì trả ảnh gốc và None.

    Chỉ tìm vùng sáng, gần hình chữ nhật, có viền ngoài tối hơn.
    Không phải bộ nhận diện mọi loại điện thoại/màn hình.
    """
    original = source.convert('RGB')
    scale = min(1.0, 1200 / max(original.size))
    small = original.resize((round(original.width * scale), round(original.height * scale)))
    rgb = np.asarray(small)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    smooth = cv2.GaussianBlur(gray, (5, 5), 0)
    height, width = gray.shape
    best = None
    best_score = 0
    masks = [cv2.threshold(smooth, threshold, 255, cv2.THRESH_BINARY)[1]
             for threshold in (145, 170, 195, 215)]
    # Màn hình có bóng/phản chiếu không tạo thành một vùng sáng liên tục.
    # Biên hình học vẫn có thể bao quanh toàn bộ màn hình trong trường hợp đó.
    masks.append(cv2.Canny(smooth, 40, 100))
    for mask in masks:
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            area = cv2.contourArea(contour)
            if not .035 * width * height < area < .85 * width * height:
                continue
            hull = cv2.convexHull(contour)
            perimeter = cv2.arcLength(hull, True)
            quad = cv2.approxPolyDP(hull, .025 * perimeter, True)
            if len(quad) != 4 or not cv2.isContourConvex(quad):
                continue
            points = ordered_corners(quad)
            if (points[:, 0].min() < 4 or points[:, 1].min() < 4
                    or points[:, 0].max() > width - 5 or points[:, 1].max() > height - 5):
                continue
            edges = np.linalg.norm(points - np.roll(points, -1, axis=0), axis=1)
            aspect = max(edges[0] + edges[2], edges[1] + edges[3]) / min(edges[0] + edges[2], edges[1] + edges[3])
            if not 1.35 < aspect < 3.0 or min(edges) < 80:
                continue
            rectangularity = area / max(cv2.contourArea(quad), 1)
            if rectangularity < .8:
                continue
            region = np.zeros_like(gray)
            cv2.fillConvexPoly(region, points.astype(np.int32), 255)
            inner = cv2.erode(region, np.ones((9, 9), np.uint8))
            ring = cv2.subtract(cv2.dilate(region, np.ones((25, 25), np.uint8)), region)
            inside = cv2.mean(gray, mask=inner)[0]
            outside = cv2.mean(gray, mask=ring)[0]
            if inside < 150 or inside - outside < 30:
                continue
            score = area * min(rectangularity, 1) * min((inside - outside) / 100, 1)
            if score > best_score:
                best, best_score = points / scale, score
    if best is None:
        return source, None
    # Nới nhẹ để giữ chữ sát mép màn hình có góc bo tròn.
    center = best.mean(axis=0)
    best = center + (best - center) * 1.015
    best[:, 0] = np.clip(best[:, 0], 0, original.width - 1)
    best[:, 1] = np.clip(best[:, 1], 0, original.height - 1)
    tl, tr, br, bl = best
    out_width = round(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
    out_height = round(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
    target = np.float32([[0, 0], [out_width - 1, 0],
                         [out_width - 1, out_height - 1], [0, out_height - 1]])
    matrix = cv2.getPerspectiveTransform(best.astype(np.float32), target)
    result = cv2.warpPerspective(np.asarray(original), matrix, (out_width, out_height),
                                 flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return Image.fromarray(result), best.tolist()
