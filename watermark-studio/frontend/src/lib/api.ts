export type EngineName = 'auto' | 'lama' | 'sdxl' | 'flux';
export type Refine = 'box' | 'strokes' | 'sam';
export type ExportFormat = 'png' | 'webp' | 'jpg';

export interface ImageDoc {
  id: string;
  name: string;
  width: number;
  height: number;
  versions: number;
}

export interface VideoDoc {
  id: string;
  name: string;
  image: ImageDoc;
  fps: number;
  duration: number;
  frames: number;
  audio: boolean;
  hdr: boolean;
}

export interface Preset {
  key: string;
  label: string;
  hint: string;
  phrases: string[];
  ocr_pattern: string | null;
  refine: Refine;
  corners_only: boolean;
  tile: number | null;
  engine: EngineName;
  dilation: number;
  feather: number;
  interactive: boolean;
}

export interface ModelInfo {
  key: string;
  label: string;
  download_gb: number;
  license: string;
  commercial_use: boolean;
  downloaded: boolean;
}

export interface SystemInfo {
  device: string;
  memory: {
    gpu_gb: number;
    process_gb: number;
    system_used_gb: number;
    system_total_gb: number;
    budget_gb: number;
  };
  loaded: string[];
  active_jobs: number;
  ffmpeg: boolean;
  models: ModelInfo[];
  presets: Preset[];
}

export interface Job<R = Record<string, unknown>> {
  id: string;
  kind: string;
  status: 'queued' | 'running' | 'done' | 'error' | 'cancelled';
  progress: number;
  message: string;
  result: R;
  error: string | null;
  elapsed: number;
}

export interface BatchItem {
  name: string;
  status: 'queued' | 'running' | 'cleaned' | 'unchanged' | 'error';
  detail: string;
}

export interface InpaintParams {
  engine: EngineName;
  dilation: number;
  feather: number;
  blend: 'auto' | 'feather' | 'poisson';
  prefill: boolean;
  prompt: string;
  negative_prompt: string;
  steps: number;
  guidance: number | null;
  strength: number;
  seed: number;
}

export interface DetectParams {
  phrases: string[];
  ocr_pattern: string | null;
  refine: Refine;
  corners_only: boolean;
  tile: number | null;
}

export class Cancelled extends Error {}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new Error('Cleanplate is not responding. Check that it is still running in Terminal.');
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    throw new Error(typeof detail === 'string' ? detail : `Request failed (${response.status}).`);
  }
  return response.json() as Promise<T>;
}

function form(fields: Record<string, string | Blob>): RequestInit {
  const body = new FormData();
  for (const [name, value] of Object.entries(fields)) body.append(name, value);
  return { method: 'POST', body };
}

function json(value: unknown): RequestInit {
  return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value) };
}

export const versionUrl = (image: ImageDoc, version: number) => `/api/images/${image.id}/versions/${version}`;
export const jobMaskUrl = (jobId: string) => `/api/jobs/${jobId}/mask.png`;
export const videoUrl = (video: VideoDoc, which: 'source' | 'clean') => `/api/videos/${video.id}/${which}.mp4`;

export const api = {
  system: () => request<SystemInfo>('/api/system'),
  unload: () => request<Job>('/api/system/unload', { method: 'POST' }),
  uploadImage: (file: File) => request<ImageDoc>('/api/images', form({ file })),
  uploadVideo: (file: File) => request<VideoDoc>('/api/videos', form({ file })),
  job: <R>(id: string) => request<Job<R>>(`/api/jobs/${id}`),
  cancel: (id: string) => request<Job>(`/api/jobs/${id}/cancel`, { method: 'POST' }),

  segment: (
    image: ImageDoc,
    version: number,
    points: { x: number; y: number; label: 0 | 1 }[],
    view: [number, number, number, number] | null,
  ) => request<Job>(`/api/images/${image.id}/segment`, json({ version, points, view })),

  detect: (image: ImageDoc, version: number, params: DetectParams) =>
    request<Job>(`/api/images/${image.id}/detect`, json({ version, ...params })),

  matte: async (image: ImageDoc, mask: Blob, dilation: number, feather: number, signal: AbortSignal) => {
    const init = form({ mask, dilation: String(dilation), feather: String(feather) });
    const response = await fetch(`/api/images/${image.id}/matte`, { ...init, signal });
    if (!response.ok) throw new Error('The matte preview failed.');
    return response.blob();
  },

  inpaint: (image: ImageDoc, version: number, mask: Blob, params: InpaintParams) =>
    request<Job>(
      `/api/images/${image.id}/inpaint`,
      form({ mask, version: String(version), params: JSON.stringify(params) }),
    ),

  processVideo: (
    video: VideoDoc,
    mask: Blob,
    params: { dilation: number; feather: number; stabilize: number; crf: number },
  ) => request<Job>(`/api/videos/${video.id}/process`, form({ mask, params: JSON.stringify(params) })),

  createBatch: () => request<{ id: string }>('/api/batches', { method: 'POST' }),
  addBatchFile: (id: string, file: File, path: string) =>
    request<{ count: number }>(`/api/batches/${id}/files`, form({ file, path })),
  startBatch: (id: string, params: unknown, mask: Blob | null) =>
    request<Job>(
      `/api/batches/${id}/start`,
      form({ params: JSON.stringify(params), ...(mask ? { mask } : {}) }),
    ),
};

/** Poll a job until it ends. Resolves with the finished job, rejects with a readable error. */
export async function follow<R>(job: Job, onUpdate: (job: Job<R>) => void, interval = 250): Promise<Job<R>> {
  for (;;) {
    const current = await api.job<R>(job.id);
    onUpdate(current);
    if (current.status === 'done') return current;
    if (current.status === 'cancelled') throw new Cancelled();
    if (current.status === 'error') throw new Error(current.error ?? 'The job failed.');
    await new Promise((resolve) => setTimeout(resolve, interval));
  }
}

export function download(url: string): void {
  const link = document.createElement('a');
  link.href = url;
  link.download = '';
  document.body.append(link);
  link.click();
  link.remove();
}
