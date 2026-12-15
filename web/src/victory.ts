const SCRIPT = '"Pacifico", "Snell Roundhand", "Brush Script MT", cursive';
const HAND = '"Gochi Hand", "Chalkboard SE", "Comic Sans MS", cursive';
const INK = "rgba(28, 25, 22, 0.9)";

export function maskVertices(mask: number[][]) {
  return mask.filter((point) => point.length >= 2 && Number.isFinite(point[0]) && Number.isFinite(point[1]));
}

// "Today I found a: " for a target with an article, "Today I found: " for one without, such as "keys".
export function captionPrompt(article: string | null) {
  return article ? `Today I found ${article}: ` : "Today I found: ";
}

// The caption takes whichever half of the picture the object is not in: the top when the object sits low.
export function captionOnTop(mask: number[][]) {
  const heights = maskVertices(mask).map((point) => point[1]);
  return heights.length >= 3 && (Math.min(...heights) + Math.max(...heights)) / 2 > 0.5;
}

export async function loadCaptionFonts() {
  try {
    await Promise.all([document.fonts.load('40px "Pacifico"'), document.fonts.load('40px "Gochi Hand"')]);
  } catch {
    // The fallback fonts still read as school lettering.
  }
}

// Writes "Today I found a: <word>" across a picture of the given size. Load the caption fonts first.
export function paintCaption(
  ctx: CanvasRenderingContext2D,
  width: number,
  height: number,
  mask: number[][],
  word: string,
  article: string | null,
) {
  const prompt = captionPrompt(article);
  let size = width * 0.075;
  const measure = () => {
    ctx.font = `${size}px ${SCRIPT}`;
    const promptWidth = ctx.measureText(prompt).width;
    ctx.font = `${size}px ${HAND}`;
    return { promptWidth, wordWidth: ctx.measureText(word).width };
  };
  let { promptWidth, wordWidth } = measure();
  const room = width * 0.9;
  if (promptWidth + wordWidth > room) {
    size *= room / (promptWidth + wordWidth);
    ({ promptWidth, wordWidth } = measure());
  }

  const baseline = captionOnTop(mask) ? height * 0.08 + size * 0.75 : height * 0.87;
  const start = (width - promptWidth - wordWidth) / 2;
  const wordStart = start + promptWidth;
  const underline = baseline + size * 0.16;

  ctx.save();
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  ctx.textBaseline = "alphabetic";
  ctx.strokeStyle = INK;
  ctx.lineWidth = size * 0.14;
  ctx.font = `${size}px ${SCRIPT}`;
  ctx.strokeText(prompt, start, baseline);
  ctx.fillStyle = "#ffffff";
  ctx.fillText(prompt, start, baseline);
  ctx.font = `${size}px ${HAND}`;
  ctx.strokeText(word, wordStart, baseline);
  for (const [color, thickness] of [[INK, size * 0.16], ["#ffffff", size * 0.06]] as const) {
    ctx.strokeStyle = color;
    ctx.lineWidth = thickness;
    ctx.beginPath();
    ctx.moveTo(wordStart - size * 0.06, underline);
    ctx.lineTo(wordStart + wordWidth + size * 0.06, underline);
    ctx.stroke();
  }
  ctx.fillStyle = "#ffd84a";
  ctx.fillText(word, wordStart, baseline);
  ctx.restore();
}

// Draws the winning frame with its outline, an optional caption and the watermark, and returns it as a PNG.
export async function renderShare(
  frame: Blob,
  mask: number[][],
  caption: string | null,
  article: string | null,
): Promise<Blob> {
  const image = await createImageBitmap(frame);
  const width = image.width;
  const height = image.height;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Could not draw the image.");
  ctx.drawImage(image, 0, 0, width, height);
  image.close();

  const points = maskVertices(mask);
  if (points.length >= 3) {
    ctx.beginPath();
    points.forEach((point, index) => {
      if (index === 0) ctx.moveTo(point[0] * width, point[1] * height);
      else ctx.lineTo(point[0] * width, point[1] * height);
    });
    ctx.closePath();
    ctx.fillStyle = "rgba(244, 240, 232, 0.45)";
    ctx.fill();
    ctx.lineWidth = Math.max(2, width / 240);
    ctx.lineJoin = "round";
    ctx.strokeStyle = "rgb(244, 240, 232)";
    ctx.stroke();
  }

  if (caption) {
    await loadCaptionFonts();
    paintCaption(ctx, width, height, mask, caption, article);
  }

  const mark = Math.max(16, Math.round(width * 0.034));
  ctx.font = `700 ${mark}px ui-sans-serif, system-ui, sans-serif`;
  ctx.textBaseline = "bottom";
  ctx.lineJoin = "round";
  ctx.lineWidth = Math.max(2, mark * 0.22);
  ctx.strokeStyle = "rgba(0, 0, 0, 0.55)";
  ctx.strokeText("finditfrenzy.com", mark * 0.8, height - mark * 0.55);
  ctx.shadowColor = "rgba(0, 0, 0, 0.7)";
  ctx.shadowBlur = mark * 0.45;
  ctx.fillStyle = "rgba(255, 255, 255, 0.76)";
  ctx.fillText("finditfrenzy.com", mark * 0.8, height - mark * 0.55);

  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("Could not draw the image."))), "image/png");
  });
}
