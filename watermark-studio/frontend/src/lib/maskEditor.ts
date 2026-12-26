/** The mask at native image resolution, with an undo history that stores only what changed. */

interface Patch {
  x: number;
  y: number;
  width: number;
  height: number;
  before: Uint8Array;
  after: Uint8Array;
}

interface Bounds {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

const RUBY = '#e5484d';
const RUBY_RGB = [229, 72, 77] as const;
const HISTORY_BYTES = 256 * 1024 * 1024;

export class MaskEditor {
  readonly canvas: HTMLCanvasElement;
  readonly width: number;
  readonly height: number;
  /** Number of masked pixels, kept up to date by every commit. */
  area = 0;

  private readonly ctx: CanvasRenderingContext2D;
  private readonly committed: Uint8Array; // Alpha channel as of the last commit
  private undoStack: Patch[] = [];
  private redoStack: Patch[] = [];
  private dirty: Bounds | null = null;
  private last: { x: number; y: number } | null = null;

  constructor(width: number, height: number, private readonly onChange: () => void) {
    this.width = width;
    this.height = height;
    this.canvas = document.createElement('canvas');
    this.canvas.width = width;
    this.canvas.height = height;
    this.ctx = this.canvas.getContext('2d', { willReadFrequently: true })!;
    this.committed = new Uint8Array(width * height);
  }

  get isEmpty(): boolean {
    return this.area === 0;
  }
  get canUndo(): boolean {
    return this.undoStack.length > 0;
  }
  get canRedo(): boolean {
    return this.redoStack.length > 0;
  }

  /** Extend the current stroke to a point given in image pixels. */
  stroke(x: number, y: number, diameter: number, erase: boolean): void {
    const from = this.last ?? { x, y };
    const { ctx } = this;
    ctx.save();
    ctx.globalCompositeOperation = erase ? 'destination-out' : 'source-over';
    ctx.strokeStyle = ctx.fillStyle = RUBY;
    ctx.lineWidth = diameter;
    ctx.lineCap = ctx.lineJoin = 'round';
    ctx.beginPath();
    if (this.last) {
      ctx.moveTo(from.x, from.y);
      ctx.lineTo(x, y);
      ctx.stroke();
    } else {
      ctx.arc(x, y, diameter / 2, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
    this.last = { x, y };
    const reach = diameter / 2 + 2;
    this.touch(
      Math.min(from.x, x) - reach,
      Math.min(from.y, y) - reach,
      Math.max(from.x, x) + reach,
      Math.max(from.y, y) + reach,
    );
  }

  endStroke(): void {
    this.last = null;
    this.commit();
  }

  rectangle(x0: number, y0: number, x1: number, y1: number, erase: boolean): void {
    const left = Math.round(Math.min(x0, x1));
    const top = Math.round(Math.min(y0, y1));
    const width = Math.round(Math.abs(x1 - x0));
    const height = Math.round(Math.abs(y1 - y0));
    if (width < 1 || height < 1) return;
    if (erase) {
      this.ctx.clearRect(left, top, width, height);
    } else {
      this.ctx.fillStyle = RUBY;
      this.ctx.fillRect(left, top, width, height);
    }
    this.touch(left, top, left + width, top + height);
    this.commit();
  }

  /** Merge a mask image whose shape is in its alpha channel. */
  merge(source: CanvasImageSource, mode: 'add' | 'replace'): void {
    const tinted = document.createElement('canvas');
    tinted.width = this.width;
    tinted.height = this.height;
    const ctx = tinted.getContext('2d')!;
    ctx.drawImage(source, 0, 0, this.width, this.height);
    ctx.globalCompositeOperation = 'source-in';
    ctx.fillStyle = RUBY;
    ctx.fillRect(0, 0, this.width, this.height);
    if (mode === 'replace') this.ctx.clearRect(0, 0, this.width, this.height);
    this.ctx.drawImage(tinted, 0, 0);
    this.touchAll();
    this.commit();
  }

  invert(): void {
    this.ctx.save();
    this.ctx.globalCompositeOperation = 'xor';
    this.ctx.fillStyle = RUBY;
    this.ctx.fillRect(0, 0, this.width, this.height);
    this.ctx.restore();
    this.touchAll();
    this.commit();
  }

  clear(): void {
    if (this.isEmpty) return;
    this.ctx.clearRect(0, 0, this.width, this.height);
    this.touchAll();
    this.commit();
  }

  undo(): void {
    const patch = this.undoStack.pop();
    if (!patch) return;
    this.write(patch, patch.before);
    this.redoStack.push(patch);
    this.onChange();
  }

  redo(): void {
    const patch = this.redoStack.pop();
    if (!patch) return;
    this.write(patch, patch.after);
    this.undoStack.push(patch);
    this.onChange();
  }

  toBlob(): Promise<Blob> {
    return new Promise((resolve, reject) =>
      this.canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('The mask could not be read.')))),
    );
  }

  private touch(x0: number, y0: number, x1: number, y1: number): void {
    const next = {
      x0: Math.max(Math.floor(x0), 0),
      y0: Math.max(Math.floor(y0), 0),
      x1: Math.min(Math.ceil(x1), this.width),
      y1: Math.min(Math.ceil(y1), this.height),
    };
    const old = this.dirty;
    this.dirty = old
      ? {
          x0: Math.min(old.x0, next.x0),
          y0: Math.min(old.y0, next.y0),
          x1: Math.max(old.x1, next.x1),
          y1: Math.max(old.y1, next.y1),
        }
      : next;
  }

  private touchAll(): void {
    this.touch(0, 0, this.width, this.height);
  }

  private commit(): void {
    const bounds = this.dirty;
    this.dirty = null;
    if (!bounds || bounds.x1 <= bounds.x0 || bounds.y1 <= bounds.y0) return;

    const { x0: x, y0: y } = bounds;
    const width = bounds.x1 - x;
    const height = bounds.y1 - y;
    const pixels = this.ctx.getImageData(x, y, width, height).data;
    const before = new Uint8Array(width * height);
    const after = new Uint8Array(width * height);
    let changed = false;
    for (let row = 0; row < height; row++) {
      const base = (y + row) * this.width + x;
      for (let column = 0; column < width; column++) {
        const index = row * width + column;
        const old = this.committed[base + column];
        const now = pixels[index * 4 + 3];
        before[index] = old;
        after[index] = now;
        if (old !== now) {
          changed = true;
          this.committed[base + column] = now;
          this.area += Number(now >= 128) - Number(old >= 128);
        }
      }
    }
    if (!changed) return;

    this.undoStack.push({ x, y, width, height, before, after });
    this.redoStack = [];
    let bytes = this.undoStack.reduce((sum, patch) => sum + patch.before.length * 2, 0);
    while (bytes > HISTORY_BYTES && this.undoStack.length > 1) {
      bytes -= this.undoStack.shift()!.before.length * 2;
    }
    this.onChange();
  }

  private write(patch: Patch, alpha: Uint8Array): void {
    const image = this.ctx.createImageData(patch.width, patch.height);
    for (let row = 0; row < patch.height; row++) {
      const base = (patch.y + row) * this.width + patch.x;
      for (let column = 0; column < patch.width; column++) {
        const index = row * patch.width + column;
        const value = alpha[index];
        image.data[index * 4] = RUBY_RGB[0];
        image.data[index * 4 + 1] = RUBY_RGB[1];
        image.data[index * 4 + 2] = RUBY_RGB[2];
        image.data[index * 4 + 3] = value;
        this.area += Number(value >= 128) - Number(this.committed[base + column] >= 128);
        this.committed[base + column] = value;
      }
    }
    this.ctx.putImageData(image, patch.x, patch.y);
  }
}
