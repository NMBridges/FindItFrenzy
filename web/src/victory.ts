export function maskVertices(mask: number[][]) {
  return mask.filter((point) => point.length >= 2 && Number.isFinite(point[0]) && Number.isFinite(point[1]));
}

export function paintVictory(
  canvas: HTMLCanvasElement,
  image: CanvasImageSource,
  width: number,
  height: number,
  mask: number[][],
) {
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.drawImage(image, 0, 0, width, height);
  const points = maskVertices(mask);
  if (points.length < 3) return;
  ctx.beginPath();
  points.forEach((point, index) => {
    const x = point[0] * width;
    const y = point[1] * height;
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.closePath();
  ctx.fillStyle = "rgba(244, 240, 232, 0.45)";
  ctx.fill();
  ctx.lineWidth = 2;
  ctx.strokeStyle = "rgb(244, 240, 232)";
  ctx.stroke();
}
