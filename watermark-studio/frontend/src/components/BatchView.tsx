import { FolderOpen, Images } from 'lucide-react';
import { useRef, useState, type DragEvent, type InputHTMLAttributes } from 'react';
import {
  api,
  Cancelled,
  download,
  follow,
  type BatchItem,
  type ExportFormat,
  type InpaintParams,
  type Job,
  type SystemInfo,
} from '../lib/api';
import type { MaskEditor } from '../lib/maskEditor';
import { DEFAULT_INPAINT, EngineFields } from './EngineFields';
import { Button, Section, Segmented, Slider, TextField } from './ui';

interface Entry {
  file: File;
  path: string;
}

interface BatchResult {
  items?: BatchItem[];
  summary?: { cleaned: number; unchanged: number; error: number; total: number };
}

const IMAGE = /\.(png|jpe?g|webp|tiff?|bmp|hei[cf])$/i;
const STATUS: Record<BatchItem['status'], { label: string; tone: string }> = {
  queued: { label: 'Waiting', tone: 'text-faint' },
  running: { label: 'Working', tone: 'text-ink' },
  cleaned: { label: 'Cleaned', tone: 'text-ok' },
  unchanged: { label: 'Nothing found', tone: 'text-dim' },
  error: { label: 'Failed', tone: 'text-ruby' },
};

/** Collect files from a drop, walking into folders. */
async function readDrop(event: DragEvent): Promise<Entry[]> {
  const roots = [...event.dataTransfer.items].map((item) => item.webkitGetAsEntry()).filter((entry) => entry !== null);
  const found: Entry[] = [];
  const walk = async (entry: FileSystemEntry): Promise<void> => {
    if (entry.isFile) {
      const file = await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, reject));
      found.push({ file, path: entry.fullPath.replace(/^\//, '') });
      return;
    }
    const reader = (entry as FileSystemDirectoryEntry).createReader();
    // readEntries returns at most 100 entries per call, so keep asking until it runs dry.
    for (;;) {
      const chunk = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject));
      if (chunk.length === 0) return;
      for (const child of chunk) await walk(child);
    }
  };
  for (const root of roots) await walk(root);
  return found;
}

export function BatchView({ system, editor }: { system: SystemInfo | null; editor: MaskEditor | null }) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [params, setParams] = useState<InpaintParams>({ ...DEFAULT_INPAINT, dilation: 8 });
  const [source, setSource] = useState<string>('corner-logo');
  const [phrase, setPhrase] = useState('watermark');
  const [placement, setPlacement] = useState<'scale' | 'corner'>('corner');
  const [format, setFormat] = useState<ExportFormat>('png');
  const [quality, setQuality] = useState(95);
  const [phase, setPhase] = useState<'idle' | 'uploading' | 'running' | 'finished'>('idle');
  const [uploaded, setUploaded] = useState(0);
  const [job, setJob] = useState<Job<BatchResult> | null>(null);
  const [batchId, setBatchId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const stopUpload = useRef(false);
  const files = useRef<HTMLInputElement>(null);
  const folder = useRef<HTMLInputElement>(null);

  const presets = system?.presets.filter((preset) => !preset.interactive) ?? [];
  const maskReady = editor !== null && !editor.isEmpty;
  const busy = phase === 'uploading' || phase === 'running';
  const items: BatchItem[] =
    job?.result.items ?? entries.map((entry) => ({ name: entry.path, status: 'queued', detail: '' }));
  const finishedCount = items.filter((item) => item.status !== 'queued' && item.status !== 'running').length;
  const hasOutput = items.some((item) => item.status === 'cleaned' || item.status === 'unchanged');

  const add = (incoming: Entry[]) => {
    const usable = incoming.filter((entry) => IMAGE.test(entry.path) && !entry.path.split('/').pop()!.startsWith('.'));
    setError(usable.length ? null : 'No supported images in there. Use PNG, JPG, WebP, TIFF, BMP or HEIC.');
    const fresh = phase === 'finished';
    if (fresh) reset();
    setEntries((old) => [...(fresh ? [] : old), ...usable]);
  };
  const addList = (list: FileList | null) =>
    list && add([...list].map((file) => ({ file, path: file.webkitRelativePath || file.name })));

  const reset = () => {
    setEntries([]);
    setJob(null);
    setBatchId(null);
    setPhase('idle');
    setError(null);
  };

  const start = async () => {
    setError(null);
    setJob(null);
    setUploaded(0);
    setPhase('uploading');
    stopUpload.current = false;
    try {
      const mask = source === 'mask' ? await editor!.toBlob() : null;
      const preset = presets.find((item) => item.key === source);
      const detect = preset
        ? {
            phrases: preset.phrases,
            ocr_pattern: preset.ocr_pattern,
            refine: preset.refine,
            corners_only: preset.corners_only,
            tile: preset.tile,
          }
        : { phrases: phrase.split(',').map((part) => part.trim()).filter(Boolean) };
      const { id } = await api.createBatch();
      for (const [index, entry] of entries.entries()) {
        if (stopUpload.current) throw new Cancelled();
        await api.addBatchFile(id, entry.file, entry.path);
        setUploaded(index + 1);
      }
      setBatchId(id);
      setPhase('running');
      const started = await api.startBatch(
        id,
        { source: mask ? 'mask' : 'detect', placement, detect, inpaint: params, format, quality },
        mask,
      );
      await follow<BatchResult>(started, setJob, 400);
      setPhase('finished');
    } catch (problem) {
      if (!(problem instanceof Cancelled)) setError((problem as Error).message);
      setPhase((old) => (old === 'running' ? 'finished' : 'idle'));
    }
  };

  const cancel = () => {
    stopUpload.current = true;
    if (job && phase === 'running') void api.cancel(job.id);
  };

  return (
    <div className="flex min-h-0 flex-1">
      <main
        className="flex min-w-0 flex-1 flex-col"
        onDragOver={(event) => {
          event.preventDefault();
          if (!busy) setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          if (!busy) void readDrop(event).then(add, () => setError('That folder could not be read.'));
        }}
      >
        <input
          ref={files}
          type="file"
          multiple
          accept="image/*,.heic,.heif"
          hidden
          onChange={(event) => {
            addList(event.target.files);
            event.target.value = '';
          }}
        />
        <input
          ref={folder}
          type="file"
          hidden
          {...({ webkitdirectory: '' } as InputHTMLAttributes<HTMLInputElement>)}
          onChange={(event) => {
            addList(event.target.files);
            event.target.value = '';
          }}
        />

        {items.length === 0 ? (
          <div
            className={`m-8 flex flex-1 flex-col items-center justify-center gap-4 rounded-xl border border-dashed ${
              dragging ? 'border-ink bg-panel' : 'border-line'
            }`}
          >
            <p className="text-lg">Drop a folder of images</p>
            <div className="flex gap-2">
              <Button tone="primary" onClick={() => folder.current?.click()}>
                <FolderOpen size={15} /> Choose folder
              </Button>
              <Button onClick={() => files.current?.click()}>
                <Images size={15} /> Choose images
              </Button>
            </div>
            <p className="max-w-sm text-center text-dim">
              Originals are never changed. Cleaned copies come back as one ZIP with the same folder structure.
            </p>
          </div>
        ) : (
          <>
            <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line px-4">
              <span className="mr-auto">
                {items.length} {items.length === 1 ? 'image' : 'images'}
                {job && <span className="text-dim">, {finishedCount} finished</span>}
              </span>
              {!busy && (
                <>
                  <Button tone="bare" onClick={() => files.current?.click()}>
                    Add images
                  </Button>
                  <Button tone="bare" onClick={reset}>
                    Clear list
                  </Button>
                </>
              )}
            </div>
            <ul className="scroll min-h-0 flex-1">
              {items.map((item, index) => (
                <li key={index} className="flex items-baseline gap-4 border-b border-line/50 px-4 py-2">
                  <span className="min-w-0 flex-1 truncate" title={item.name}>
                    {item.name}
                  </span>
                  {item.status === 'error' && (
                    <span className="max-w-[45%] truncate text-xs text-dim" title={item.detail}>
                      {item.detail}
                    </span>
                  )}
                  <span className={`w-24 shrink-0 text-right ${STATUS[item.status].tone}`}>
                    {STATUS[item.status].label}
                  </span>
                </li>
              ))}
            </ul>
          </>
        )}
      </main>

      <aside className="flex w-80 shrink-0 flex-col border-l border-line bg-panel">
        <div className="scroll min-h-0 flex-1">
          <Section title="What to remove">
            <div role="radiogroup" aria-label="What to remove" className="flex flex-col gap-1">
              {[
                ...presets.map((preset) => ({ key: preset.key, label: preset.label, hint: preset.hint, off: false })),
                { key: 'custom', label: 'Something else', hint: 'Describe it in words', off: false },
                {
                  key: 'mask',
                  label: 'Mask from the editor',
                  hint: maskReady ? 'Same area on every image' : 'Paint a mask in the Editor tab first',
                  off: !maskReady,
                },
              ].map((option) => (
                <button
                  key={option.key}
                  type="button"
                  role="radio"
                  aria-checked={source === option.key}
                  disabled={option.off || busy}
                  onClick={() => setSource(option.key)}
                  className={`rounded-md px-3 py-2 text-left transition-colors disabled:opacity-40 ${
                    source === option.key ? 'bg-hover' : 'bg-raised hover:bg-hover/60'
                  }`}
                >
                  <span className="block">{option.label}</span>
                  <span className="block text-xs text-dim">{option.hint}</span>
                </button>
              ))}
            </div>
            {source === 'custom' && (
              <TextField label="Look for" value={phrase} placeholder="watermark, logo" onChange={setPhrase} />
            )}
            {source === 'mask' && (
              <Segmented
                label="Mask placement"
                value={placement}
                options={[
                  { value: 'corner', label: 'Fixed size', title: 'Same pixels, measured from the nearest corner' },
                  { value: 'scale', label: 'Scale to image', title: 'Stretches with each image' },
                ]}
                onChange={setPlacement}
              />
            )}
          </Section>
          <Section title="Rebuild">
            <EngineFields
              params={params}
              models={system?.models ?? []}
              onChange={(patch) => setParams((old) => ({ ...old, ...patch }))}
            />
            <Slider
              label="Expand mask"
              unit=" px"
              min={0}
              max={40}
              value={params.dilation}
              onChange={(dilation) => setParams((old) => ({ ...old, dilation }))}
            />
          </Section>
          <Section title="Export">
            <Segmented
              label="Format"
              value={format}
              options={[
                { value: 'png', label: 'PNG' },
                { value: 'webp', label: 'WebP' },
                { value: 'jpg', label: 'JPG' },
              ]}
              onChange={setFormat}
            />
            {format !== 'png' && (
              <Slider label="Quality" min={70} max={100} value={quality} onChange={setQuality} />
            )}
          </Section>
        </div>
        <div className="flex flex-col gap-2 border-t border-line p-4">
          {error && (
            <p role="alert" className="text-ruby">
              {error}
            </p>
          )}
          {busy ? (
            <>
              <div className="h-1 overflow-hidden rounded bg-pit">
                <div
                  className="h-full bg-ink transition-[width]"
                  style={{
                    width: `${100 * (phase === 'uploading' ? uploaded / Math.max(entries.length, 1) : (job?.progress ?? 0))}%`,
                  }}
                />
              </div>
              <p aria-live="polite" className="truncate text-dim">
                {phase === 'uploading' ? `Reading ${uploaded} of ${entries.length}` : (job?.message ?? 'Starting')}
              </p>
              <Button onClick={cancel}>Stop</Button>
            </>
          ) : (
            <>
              {phase === 'finished' && hasOutput && batchId && (
                <Button tone="primary" className="h-9" onClick={() => download(`/api/batches/${batchId}/download`)}>
                  Download ZIP
                </Button>
              )}
              <Button
                tone={phase === 'finished' ? 'quiet' : 'primary'}
                className="h-9"
                disabled={entries.length === 0 || (source === 'mask' && !maskReady) || (source === 'custom' && !phrase.trim())}
                onClick={() => void start()}
              >
                {phase === 'finished' ? 'Run again' : entries.length === 0 ? 'Clean images' : `Clean ${entries.length} ${entries.length === 1 ? 'image' : 'images'}`}
              </Button>
            </>
          )}
        </div>
      </aside>
    </div>
  );
}
