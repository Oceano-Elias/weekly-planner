import { Contrast, Eye, EyeOff, ImageUp, Maximize, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  api,
  Cancelled,
  download,
  follow,
  jobMaskUrl,
  versionUrl,
  videoUrl,
  type DetectParams,
  type ExportFormat,
  type ImageDoc,
  type InpaintParams,
  type Job,
  type Preset,
  type Refine,
  type SystemInfo,
  type VideoDoc,
} from '../lib/api';
import { MaskEditor } from '../lib/maskEditor';
import { DEFAULT_INPAINT, EngineFields } from './EngineFields';
import { ToolRail } from './ToolRail';
import { Button, Section, Segmented, Slider, TextField } from './ui';
import { Viewport, type MaskView, type SegmentPoint, type Tool, type ViewportHandle } from './Viewport';

const ACCEPT = 'image/*,.heic,.heif,video/mp4,video/quicktime,.m4v';
const VIDEO = /\.(mp4|mov|m4v)$/i;
const MASK_VIEWS: MaskView[] = ['overlay', 'matte', 'hidden'];

interface Doc {
  image: ImageDoc;
  video: VideoDoc | null;
}

function loadImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error('An image could not be loaded.'));
    image.src = url;
  });
}

export function Editor(props: {
  active: boolean;
  system: SystemInfo | null;
  onEditor: (editor: MaskEditor | null) => void;
  onHelp: () => void;
}) {
  const { active, system, onEditor, onHelp } = props;
  const [doc, setDoc] = useState<Doc | null>(null);
  const [editor, setEditor] = useState<MaskEditor | null>(null);
  const [revision, setRevision] = useState(0); // Bumped on every mask change
  const [history, setHistory] = useState<number[]>([0]); // Accepted versions; the last one is the source
  const [result, setResult] = useState<number | null>(null);
  const [cleanVideo, setCleanVideo] = useState<string | null>(null);

  const [tool, setTool] = useState<Tool>('brush');
  const [brush, setBrush] = useState(40);
  const [maskView, setMaskView] = useState<MaskView>('overlay');
  const [maskOpacity, setMaskOpacity] = useState(0.55);
  const [matteUrl, setMatteUrl] = useState<string | null>(null);
  const [comparing, setComparing] = useState(true);
  const [peek, setPeek] = useState(false);
  const [spacePan, setSpacePan] = useState(false);
  const [zoom, setZoom] = useState(1);

  const [points, setPoints] = useState<SegmentPoint[]>([]);
  const [proposal, setProposal] = useState<string | null>(null);
  const segmentView = useRef<[number, number, number, number] | null>(null);
  const segmentRun = useRef(0);

  const [preset, setPreset] = useState<string | null>(null);
  const [phrase, setPhrase] = useState('watermark');
  const [refine, setRefine] = useState<Refine>('box');
  const [params, setParams] = useState<InpaintParams>(DEFAULT_INPAINT);
  const [stabilize, setStabilize] = useState(0.7);
  const [format, setFormat] = useState<ExportFormat>('png');
  const [quality, setQuality] = useState(95);

  const [job, setJob] = useState<Job | null>(null);
  const [opening, setOpening] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);

  const viewport = useRef<ViewportHandle>(null);
  const picker = useRef<HTMLInputElement>(null);

  const source = history[history.length - 1];
  const busy = job !== null || opening !== null;
  const hasMask = editor !== null && !editor.isEmpty;
  const patch = useCallback((next: Partial<InpaintParams>) => setParams((old) => ({ ...old, ...next })), []);

  const fail = useCallback((problem: unknown) => {
    if (!(problem instanceof Cancelled)) setError((problem as Error).message);
  }, []);

  const clearSelection = useCallback(() => {
    segmentRun.current += 1;
    segmentView.current = null;
    setPoints([]);
    setProposal(null);
  }, []);

  /** Run a job with progress in the status bar. */
  const track = useCallback(async <R,>(start: Promise<Job>): Promise<Job<R>> => {
    setError(null);
    setNotice(null);
    try {
      const started = await start;
      setJob(started);
      return await follow<R>(started, (update) => setJob(update as Job));
    } finally {
      setJob(null);
    }
  }, []);

  // ---------------------------------------------------------------- open

  const open = useCallback(
    async (file: File) => {
      setError(null);
      setNotice(null);
      setOpening(file.name);
      try {
        const video = VIDEO.test(file.name) ? await api.uploadVideo(file) : null;
        const image = video ? video.image : await api.uploadImage(file);
        await loadImage(versionUrl(image, 0));
        const mask = new MaskEditor(image.width, image.height, () => setRevision((old) => old + 1));
        clearSelection();
        setDoc({ image, video });
        setEditor(mask);
        onEditor(mask);
        setHistory([0]);
        setResult(null);
        setCleanVideo(null);
        setPreset(null);
        setMaskView('overlay');
        setBrush(Math.max(Math.round(Math.max(image.width, image.height) / 40), 8));
        if (video) patch({ engine: 'lama' });
        if (video?.hdr) setNotice('This is an HDR video. The cleaned copy keeps its colours but is reduced to 8 bits.');
      } catch (problem) {
        fail(problem);
      } finally {
        setOpening(null);
      }
    },
    [clearSelection, fail, onEditor, patch],
  );

  useEffect(() => {
    if (!active) return;
    const onPaste = (event: ClipboardEvent) => {
      const file = [...(event.clipboardData?.files ?? [])][0];
      if (file && !busy) void open(file);
    };
    window.addEventListener('paste', onPaste);
    return () => window.removeEventListener('paste', onPaste);
  }, [active, busy, open]);

  // ---------------------------------------------------------------- masking

  const detect = useCallback(
    async (settings: DetectParams, replace: boolean) => {
      if (!doc || !editor || busy) return;
      try {
        const done = await track<{ detections: unknown[]; coverage: number }>(
          api.detect(doc.image, source, settings),
        );
        if (done.result.detections.length === 0) {
          setNotice('Nothing found. Paint over the mark, or click it with the select tool.');
          return;
        }
        editor.merge(await loadImage(jobMaskUrl(done.id)), replace ? 'replace' : 'add');
        setMaskView((old) => (old === 'hidden' ? 'overlay' : old));
        setResult(null);
        const count = done.result.detections.length;
        setNotice(`Found ${count} ${count === 1 ? 'area' : 'areas'}. Check the mask, then press Remove.`);
      } catch (problem) {
        fail(problem);
      }
    },
    [busy, doc, editor, fail, source, track],
  );

  const detectPhrase = useCallback(() => {
    const phrases = phrase.split(',').map((part) => part.trim()).filter(Boolean);
    if (phrases.length === 0) return;
    void detect({ phrases, ocr_pattern: null, refine, corners_only: false, tile: null }, false);
  }, [detect, phrase, refine]);

  const applyPreset = useCallback(
    (item: Preset) => {
      if (busy) return;
      setPreset(item.key);
      patch({ engine: doc?.video ? 'lama' : item.engine, dilation: item.dilation, feather: item.feather, guidance: null });
      if (item.interactive) {
        setTool('segment');
        setNotice('Click the object. ⌥-click anything that should stay.');
        return;
      }
      const { phrases, ocr_pattern, refine: mode, corners_only, tile } = item;
      void detect({ phrases, ocr_pattern, refine: mode, corners_only, tile }, true);
    },
    [busy, detect, doc, patch],
  );

  const addPoint = useCallback(
    async (point: SegmentPoint) => {
      if (!doc || busy) return;
      const view = segmentView.current;
      const inside = view && point.x >= view[0] && point.y >= view[1] && point.x < view[2] && point.y < view[3];
      // The first click fixes the area SAM looks at: zooming in first gives a finer mask.
      if (points.length === 0) segmentView.current = viewport.current?.visibleRect() ?? null;
      else if (view && !inside) segmentView.current = null;

      const next = [...points, point];
      setPoints(next);
      setError(null);
      setMaskView((old) => (old === 'matte' ? 'overlay' : old));
      const run = ++segmentRun.current;
      try {
        const started = await api.segment(doc.image, source, next, segmentView.current);
        const done = await follow(
          started,
          (update) => {
            // Stay quiet for quick clicks; only a download or model load needs the status bar.
            if (run === segmentRun.current && update.elapsed > 1) setNotice(update.message);
          },
          80,
        );
        if (run !== segmentRun.current) return;
        const url = jobMaskUrl(done.id);
        await loadImage(url);
        if (run === segmentRun.current) {
          setProposal(url);
          setNotice(null);
        }
      } catch (problem) {
        if (run === segmentRun.current) fail(problem);
      }
    },
    [busy, doc, fail, points, source],
  );

  const acceptProposal = useCallback(async () => {
    if (!proposal || !editor) return;
    try {
      editor.merge(await loadImage(proposal), 'add');
      clearSelection();
    } catch (problem) {
      fail(problem);
    }
  }, [clearSelection, editor, fail, proposal]);

  // The matte shows what expand and feather really do, so it is computed by the server code itself.
  useEffect(() => {
    if (maskView !== 'matte' || !doc || !editor) return;
    const abort = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const blob = await api.matte(doc.image, await editor.toBlob(), params.dilation, params.feather, abort.signal);
        if (!abort.signal.aborted) setMatteUrl(URL.createObjectURL(blob));
      } catch (problem) {
        if (!abort.signal.aborted) fail(problem);
      }
    }, 150);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [maskView, doc, editor, revision, params.dilation, params.feather, fail]);

  // The previous matte stays up until its replacement is ready, then it is released.
  useEffect(() => () => void (matteUrl && URL.revokeObjectURL(matteUrl)), [matteUrl]);
  useEffect(() => {
    if (maskView !== 'matte') setMatteUrl(null);
  }, [maskView, doc]);

  // ---------------------------------------------------------------- removal

  const remove = useCallback(async () => {
    if (!doc || !editor || busy) return;
    if (proposal) await acceptProposal();
    if (editor.isEmpty) {
      setNotice('Nothing is masked yet. Paint over what should disappear, or pick a preset.');
      return;
    }
    try {
      const mask = await editor.toBlob();
      if (doc.video) {
        await track(
          api.processVideo(doc.video, mask, {
            dilation: params.dilation,
            feather: params.feather,
            stabilize,
            crf: 16,
          }),
        );
        setCleanVideo(`${videoUrl(doc.video, 'clean')}?t=${Date.now()}`);
        return;
      }
      const done = await track<{ version: number; method: 'recovered' | 'repainted' }>(api.inpaint(doc.image, source, mask, params));
      await loadImage(versionUrl(doc.image, done.result.version));
      setResult(done.result.version);
      setMaskView('hidden');
      setComparing(true);
      const seconds = `${done.elapsed.toFixed(1)} s`;
      const share = editor.area / (editor.width * editor.height);
      if (done.result.method === 'recovered') {
        setNotice(`Recovered the original photo under the watermark in ${seconds}.`);
      } else if (params.engine === 'auto' && share > 0.15) {
        setNotice(
          `Repainted in ${seconds}. No repeating see-through mark was found, so this large area is a reconstruction.`,
        );
      } else {
        setNotice(`Repainted in ${seconds}.`);
      }
    } catch (problem) {
      fail(problem);
    }
  }, [acceptProposal, busy, doc, editor, fail, params, proposal, source, stabilize, track]);

  const keep = useCallback(() => {
    if (result === null || !editor) return;
    setHistory((old) => [...old, result]);
    setResult(null);
    editor.clear();
    clearSelection();
    setMaskView('overlay');
    setNotice(null);
  }, [clearSelection, editor, result]);

  const discard = useCallback(() => {
    setResult(null);
    setMaskView('overlay');
    setNotice(null);
  }, []);

  const stepBack = useCallback(() => {
    setHistory((old) => (old.length > 1 ? old.slice(0, -1) : old));
    setResult(null);
    clearSelection();
  }, [clearSelection]);

  const exportResult = useCallback(() => {
    if (!doc) return;
    if (doc.video) {
      if (cleanVideo) download(`${videoUrl(doc.video, 'clean')}?download=true`);
      return;
    }
    download(`/api/images/${doc.image.id}/export?version=${result ?? source}&format=${format}&quality=${quality}`);
  }, [cleanVideo, doc, format, quality, result, source]);

  const cancel = useCallback(() => {
    if (job) void api.cancel(job.id).catch(fail);
  }, [fail, job]);

  // ---------------------------------------------------------------- keyboard

  const keys = useRef<(event: KeyboardEvent) => void>(() => {});
  keys.current = (event) => {
    const target = event.target as HTMLElement;
    const typing = target.matches('textarea, select, input:not([type=range]):not([type=checkbox])');
    const command = event.metaKey || event.ctrlKey;
    const key = event.key.toLowerCase();
    if (document.querySelector('dialog[open]')) return;

    const run = (action: () => unknown) => {
      event.preventDefault();
      void action();
    };
    if (command) {
      if (key === 'enter') run(remove);
      else if (key === 's') run(exportResult);
      else if (key === 'o') run(() => picker.current?.click());
      else if (key === 'z' && !typing && !job) run(() => (event.shiftKey ? editor?.redo() : editor?.undo()));
      return;
    }
    if (key === 'escape') {
      if (typing) target.blur();
      else if (job) run(cancel);
      else if (points.length) run(clearSelection);
      return;
    }
    if (typing) return;
    if (event.code === 'Space') {
      // Leave Space to a focused button, which it activates.
      if (!target.closest('button, summary, [type=checkbox]')) run(() => setSpacePan(true));
      return;
    }
    if (key === '?') return run(onHelp);
    if (!doc || cleanVideo) return;
    if (key === '\\') return run(() => setPeek(true));
    if (event.repeat && !['[', ']', '+', '=', '-'].includes(key)) return;

    const step = Math.max(Math.round(brush * 0.15), 1);
    const actions: Record<string, () => unknown> = {
      b: () => setTool('brush'),
      e: () => setTool('eraser'),
      r: () => setTool('rect'),
      s: () => setTool('segment'),
      h: () => setTool('pan'),
      '[': () => setBrush((old) => Math.max(old - step, 1)),
      ']': () => setBrush((old) => Math.min(old + step, 1000)),
      m: () => setMaskView((old) => MASK_VIEWS[(MASK_VIEWS.indexOf(old) + 1) % MASK_VIEWS.length]),
      c: () => setComparing((old) => !old),
      a: detectPhrase,
      k: keep,
      i: () => !job && editor?.invert(),
      backspace: () => !job && editor?.clear(),
      delete: () => !job && editor?.clear(),
      '0': () => viewport.current?.fit(),
      '1': () => viewport.current?.zoomTo(1),
      '+': () => viewport.current?.zoomBy(1.25),
      '=': () => viewport.current?.zoomBy(1.25),
      '-': () => viewport.current?.zoomBy(0.8),
    };
    if (key === 'enter' && proposal && !target.closest('button')) run(acceptProposal);
    else if (Object.hasOwn(actions, key)) run(actions[key]);
  };

  useEffect(() => {
    if (!active) return;
    const down = (event: KeyboardEvent) => keys.current(event);
    const up = (event: KeyboardEvent) => {
      if (event.code === 'Space') setSpacePan(false);
      if (event.key === '\\') setPeek(false);
    };
    const release = () => {
      setSpacePan(false);
      setPeek(false);
    };
    window.addEventListener('keydown', down);
    window.addEventListener('keyup', up);
    window.addEventListener('blur', release);
    return () => {
      window.removeEventListener('keydown', down);
      window.removeEventListener('keyup', up);
      window.removeEventListener('blur', release);
    };
  }, [active]);

  // ---------------------------------------------------------------- render

  const coverage = useMemo(
    () => (editor ? (editor.area / (editor.width * editor.height)) * 100 : 0),
    [editor, revision],
  );

  return (
    <div
      className="flex min-h-0 flex-1"
      onDragOver={(event) => {
        event.preventDefault();
        setDragging(true);
      }}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
      }}
      onDrop={(event) => {
        event.preventDefault();
        setDragging(false);
        const file = event.dataTransfer.files[0];
        if (file && !busy) void open(file);
      }}
    >
      <input
        ref={picker}
        type="file"
        accept={ACCEPT}
        hidden
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) void open(file);
        }}
      />
      {doc && (
        <ToolRail
          tool={tool}
          canUndo={!job && (editor?.canUndo ?? false)}
          canRedo={!job && (editor?.canRedo ?? false)}
          onTool={setTool}
          onUndo={() => editor?.undo()}
          onRedo={() => editor?.redo()}
        />
      )}

      <main className="relative flex min-w-0 flex-1 flex-col">
        {doc && editor ? (
          <>
            <div className="flex h-11 shrink-0 items-center gap-2 border-b border-line bg-panel px-3">
              <span className="mr-auto min-w-0 truncate" title={doc.image.name}>
                {doc.video?.name ?? doc.image.name}
                <span className="ml-2 font-mono text-xs text-dim">
                  {doc.image.width}×{doc.image.height}
                  {doc.video && `  ${doc.video.fps} fps  ${doc.video.duration} s`}
                </span>
              </span>
              {(tool === 'brush' || tool === 'eraser') && !cleanVideo && (
                <label className="flex w-48 items-center gap-2 text-dim">
                  Size
                  <input
                    type="range"
                    min={1}
                    max={400}
                    value={Math.min(brush, 400)}
                    style={{ '--fill': `${Math.min(brush / 4, 100)}%` } as React.CSSProperties}
                    onChange={(event) => setBrush(Number(event.target.value))}
                    onPointerUp={(event) => event.currentTarget.blur()}
                  />
                  <span className="w-8 text-right font-mono text-xs tabular-nums text-ink">{brush}</span>
                </label>
              )}
              <Button
                tone="bare"
                title="Mask: overlay, matte, hidden (M)"
                onClick={() => setMaskView((old) => MASK_VIEWS[(MASK_VIEWS.indexOf(old) + 1) % MASK_VIEWS.length])}
              >
                {maskView === 'overlay' ? <Eye size={15} /> : maskView === 'matte' ? <Contrast size={15} /> : <EyeOff size={15} />}
                {maskView === 'overlay' ? 'Overlay' : maskView === 'matte' ? 'Matte' : 'Mask hidden'}
              </Button>
              <Button tone="bare" title="Fit to window (0)" onClick={() => viewport.current?.fit()}>
                <Maximize size={14} />
                <span className="w-10 text-right font-mono text-xs tabular-nums">{Math.round(zoom * 100)}%</span>
              </Button>
              <Button tone="bare" title="Open another file (⌘O)" disabled={busy} onClick={() => picker.current?.click()}>
                <ImageUp size={15} /> Open
              </Button>
            </div>

            <div className="relative min-h-0 flex-1">
              {cleanVideo && doc.video ? (
                <div className="flex size-full flex-col items-center justify-center gap-4 p-8">
                  <video src={cleanVideo} controls autoPlay loop className="min-h-0 max-w-full rounded" />
                  <Button onClick={() => setCleanVideo(null)}>Back to the mask</Button>
                </div>
              ) : (
                <Viewport
                  key={doc.image.id}
                  ref={viewport}
                  width={doc.image.width}
                  height={doc.image.height}
                  baseUrl={versionUrl(doc.image, source)}
                  resultUrl={result === null ? null : versionUrl(doc.image, result)}
                  comparing={comparing}
                  peek={peek}
                  editor={editor}
                  tool={job ? 'pan' : tool}
                  spacePan={spacePan}
                  brush={brush}
                  maskView={maskView}
                  maskOpacity={maskOpacity}
                  matteUrl={matteUrl}
                  points={points}
                  proposalUrl={proposal}
                  onPoint={(point) => void addPoint(point)}
                  onZoom={setZoom}
                />
              )}
              {points.length > 0 && !job && (
                <div className="absolute bottom-4 left-1/2 flex -translate-x-1/2 items-center gap-1 rounded-lg border border-line bg-panel p-1.5 shadow-lg">
                  <span className="px-2 text-dim">{proposal ? 'Click to add, ⌥-click to exclude' : 'Selecting…'}</span>
                  <Button tone="bare" onClick={clearSelection}>
                    Discard
                  </Button>
                  <Button tone="primary" disabled={!proposal} onClick={() => void acceptProposal()}>
                    Add to mask
                  </Button>
                </div>
              )}
            </div>
          </>
        ) : (
          <div className="flex flex-1 flex-col items-center justify-center gap-5 p-8">
            <p className="text-2xl font-semibold tracking-tight">Drop a photo or video to clean</p>
            <Button tone="primary" className="h-10 px-5" disabled={busy} onClick={() => picker.current?.click()}>
              {opening ? 'Opening…' : 'Choose a file'}
            </Button>
            <p className="max-w-md text-center text-dim">
              PNG, JPG, WebP, TIFF, HEIC, MP4 or MOV. Everything is processed on this Mac, and your original file is never
              changed.
            </p>
          </div>
        )}

        {dragging && (
          <div className="pointer-events-none absolute inset-2 z-10 flex items-center justify-center rounded-xl border-2 border-dashed border-ink bg-pit/80 text-lg">
            Drop to open
          </div>
        )}

        {(job || error || notice || opening) && (
          <div className="relative flex min-h-10 shrink-0 items-center gap-3 border-t border-line bg-panel px-4 py-2">
            {job && (
              <div className="absolute inset-x-0 top-0 h-0.5 bg-pit">
                <div className="h-full bg-ink transition-[width]" style={{ width: `${job.progress * 100}%` }} />
              </div>
            )}
            <p
              role={error ? 'alert' : 'status'}
              className={`min-w-0 flex-1 ${error && !job ? 'text-ruby' : 'text-dim'}`}
            >
              {job ? job.message : (error ?? (opening ? `Opening ${opening}` : notice))}
            </p>
            {job ? (
              <>
                <span className="font-mono text-xs tabular-nums text-dim">{Math.floor(job.elapsed)} s</span>
                <Button onClick={cancel}>Cancel</Button>
              </>
            ) : (
              !opening && (
                <Button
                  tone="bare"
                  aria-label="Dismiss"
                  className="px-2"
                  onClick={() => {
                    setError(null);
                    setNotice(null);
                  }}
                >
                  <X size={14} />
                </Button>
              )
            )}
          </div>
        )}
      </main>

      {doc && editor && (
        <aside className="flex w-80 shrink-0 flex-col border-l border-line bg-panel">
          <div className="scroll min-h-0 flex-1">
            <Section title="Find">
              <div className="grid grid-cols-2 gap-1.5">
                {system?.presets.map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    title={item.hint}
                    aria-pressed={preset === item.key}
                    disabled={busy}
                    onClick={() => applyPreset(item)}
                    className={`rounded-md px-3 py-2 text-left transition-colors disabled:opacity-40 ${
                      preset === item.key ? 'bg-hover' : 'bg-raised hover:bg-hover'
                    }`}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
              <div className="flex items-end gap-1.5">
                <div className="min-w-0 flex-1">
                  <TextField
                    label="Or describe it"
                    value={phrase}
                    placeholder="watermark, logo"
                    onChange={setPhrase}
                    onSubmit={detectPhrase}
                  />
                </div>
                <Button disabled={busy || !phrase.trim()} onClick={detectPhrase}>
                  Detect
                </Button>
              </div>
              <Segmented
                label="Mask shape"
                value={refine}
                options={[
                  { value: 'box', label: 'Whole area' },
                  { value: 'strokes', label: 'Letters', title: 'Only the strokes. Best on plain backgrounds.' },
                  { value: 'sam', label: 'Outline', title: 'Follows the shape of the object (SAM 2)' },
                ]}
                onChange={setRefine}
              />
            </Section>

            <Section
              title="Mask"
              aside={
                <span className="font-mono text-xs tabular-nums text-dim">
                  {coverage > 0 && coverage < 0.1 ? '<0.1' : coverage.toFixed(1)}%
                </span>
              }
            >
              <Slider
                label="Expand"
                hint="Grows the mask to catch soft edges and shadows"
                unit=" px"
                min={0}
                max={64}
                value={params.dilation}
                onChange={(dilation) => patch({ dilation })}
              />
              <Slider
                label="Feather"
                hint="Soft transition outside the mask"
                unit=" px"
                min={0}
                max={64}
                value={params.feather}
                onChange={(feather) => patch({ feather })}
              />
              <Slider
                label="Overlay strength"
                unit="%"
                min={10}
                max={100}
                value={Math.round(maskOpacity * 100)}
                onChange={(value) => setMaskOpacity(value / 100)}
              />
              <div className="flex gap-1.5">
                <Button className="flex-1" disabled={job !== null} title="Invert mask (I)" onClick={() => editor.invert()}>
                  Invert
                </Button>
                <Button className="flex-1" disabled={!hasMask || job !== null} title="Clear mask (⌫)" onClick={() => editor.clear()}>
                  Clear
                </Button>
              </div>
            </Section>

            {doc.video ? (
              <Section title="Video">
                <p className="text-dim">
                  The mask applies to every frame, so it suits marks that stay in place.
                  {doc.video.audio ? ' Audio is kept.' : ' This video has no audio.'}
                </p>
                <Slider
                  label="Steadiness"
                  hint="Reduces shimmer while the background stands still"
                  min={0}
                  max={0.95}
                  step={0.05}
                  value={stabilize}
                  onChange={setStabilize}
                />
              </Section>
            ) : (
              <>
                <Section title="Rebuild">
                  <EngineFields params={params} models={system?.models ?? []} onChange={patch} />
                  <Segmented
                    label="Blending"
                    value={params.blend}
                    options={[
                      { value: 'auto', label: 'Auto blend' },
                      { value: 'feather', label: 'Feather' },
                      { value: 'poisson', label: 'Poisson', title: 'Matches colour and light at the edge' },
                    ]}
                    onChange={(blend) => patch({ blend })}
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
                    <Slider
                      label={format === 'webp' && quality === 100 ? 'Quality (lossless)' : 'Quality'}
                      min={70}
                      max={100}
                      value={quality}
                      onChange={setQuality}
                    />
                  )}
                  {history.length > 1 && (
                    <Button tone="bare" disabled={busy} onClick={stepBack}>
                      Go back one edit ({history.length - 1})
                    </Button>
                  )}
                </Section>
              </>
            )}
          </div>

          <div className="flex flex-col gap-2 border-t border-line p-4">
            {result !== null && !job && (
              <div className="flex gap-1.5">
                <Button className="flex-1" title="Keep and continue (K)" onClick={keep}>
                  Keep and continue
                </Button>
                <Button tone="bare" onClick={discard}>
                  Discard
                </Button>
              </div>
            )}
            <div className="flex gap-1.5">
              <Button
                tone="primary"
                className="h-10 flex-1"
                title="⌘Return"
                disabled={busy || (!hasMask && !proposal)}
                onClick={() => void remove()}
              >
                {result !== null || cleanVideo ? 'Remove again' : 'Remove'}
              </Button>
              <Button
                className="h-10"
                title="Export (⌘S)"
                disabled={busy || (doc.video !== null && !cleanVideo)}
                onClick={exportResult}
              >
                Export
              </Button>
            </div>
          </div>
        </aside>
      )}
    </div>
  );
}
