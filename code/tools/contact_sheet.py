"""Build a labelled contact sheet of frames from a video window (or a resized still)."""
import sys, os
import cv2
import numpy as np

def sheet(path, start_ms=None, end_ms=None, n=6, out=None, width=320):
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    dur = total / fps * 1000
    s = 0 if start_ms is None else start_ms
    e = dur if end_ms is None else min(end_ms, dur - 1)
    tiles = []
    for i in range(n):
        t = s + (e - s) * (i + 0.5) / n
        cap.set(cv2.CAP_PROP_POS_MSEC, t)
        ok, fr = cap.read()
        if not ok:
            continue
        h = int(fr.shape[0] * width / fr.shape[1])
        fr = cv2.resize(fr, (width, h))
        cv2.rectangle(fr, (0, 0), (110, 22), (0, 0, 0), -1)
        cv2.putText(fr, f"{t/1000:.1f}s", (4, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
        tiles.append(fr)
    if not tiles:
        return None, dur
    h = max(t.shape[0] for t in tiles)
    tiles = [cv2.copyMakeBorder(t, 0, h - t.shape[0], 0, 2, cv2.BORDER_CONSTANT) for t in tiles]
    cols = 3
    rows = [np.hstack(tiles[i:i + cols] + [np.zeros_like(tiles[0])] * (cols - len(tiles[i:i + cols]))) for i in range(0, len(tiles), cols)]
    img = np.vstack(rows)
    cv2.imwrite(out, img)
    return out, dur

if __name__ == "__main__":
    p = sys.argv[1]; a = int(sys.argv[2]) if len(sys.argv) > 2 else None; b = int(sys.argv[3]) if len(sys.argv) > 3 else None
    print(sheet(p, a, b, out=sys.argv[4] if len(sys.argv) > 4 else "sheet.png"))
