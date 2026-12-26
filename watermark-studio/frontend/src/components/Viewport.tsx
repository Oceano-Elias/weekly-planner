import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from 'react';
import type { MaskEditor } from '../lib/maskEditor';

export type Tool = 'brush' | 'eraser' | 'rect' | 'segment' | 'pan';
export type MaskView = 'overlay' | 'matte' | 'hidden';

export interface SegmentPoint {
  x: number;
  y: number;
  label: 0 | 1;
}

export interface ViewportHandle {
  fit(): void;
  zoomTo(scale: number): void;
  zoomBy(factor: number): void;
  /** Visible part of the image in image pixels, or null when (almost) all of it is visible. */
  visibleRect(): [number, number, number, number] | null;
}

interface Props {
  width: number;
  height: number;
  baseUrl: string;
  resultUrl: string | null;
  comparing: boolean;
  /** While true, shows the untouched source instead of the result. */
  peek: boolean;
  editor: MaskEditor;
  tool: Tool;
  spacePan: boolean;
  brush: number;
  maskView: MaskView;
  maskOpacity: number;
  matteUrl: string | null;
  points: SegmentPoint[];
  proposalUrl: string | null;
  onPoint: (point: SegmentPoint) => void;
  onZoom: (scale: number) => void;
  children?: ReactNode;
}

interface View {
  scale: number;
  x: number;
  y: number;
}

const MIN_SCALE = 0.02;
const MAX_SCALE = 32;

export const Viewport = forwardRef<ViewportHandle, Props>(function Viewport(props, ref) {
  const { width, height, editor, tool, spacePan, brush, comparing, resultUrl, onPoint, onZoom } = props;
  const container = useRef<HTMLDivElement>(null);
  const maskSlot = useRef<HTMLDivElement>(null);
  const cursor = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<View>({ scale: 1, x: 0, y: 0 });
  const [split, setSplit] = useState(0.5);
  const [marquee, setMarquee] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
  const [panning, setPanning] = useState(false);
  const viewRef = useRef(view);
  viewRef.current = view;
  const fitted = useRef(true); // Keep fitting on window resize until the user zooms or pans.
  const gesture = useRef<{ mode: 'pan' | 'paint' | 'erase' | 'rect' | 'split'; x: number; y: number } | null>(null);

  const fit = useCallback(() => {
    const box = container.current;
    if (!box || !box.clientWidth) return;
    const margin = 32;
    const scale = Math.min((box.clientWidth - margin * 2) / width, (box.clientHeight - margin * 2) / height, 4);
    fitted.current = true;
    setView({ scale, x: (box.clientWidth - width * scale) / 2, y: (box.clientHeight - height * scale) / 2 });
  }, [width, height]);

  const zoomAt = useCallback((factor: number, clientX?: number, clientY?: number) => {
    const box = container.current!.getBoundingClientRect();
    const px = clientX === undefined ? box.width / 2 : clientX - box.left;
    const py = clientY === undefined ? box.height / 2 : clientY - box.top;
    fitted.current = false;
    setView((old) => {
      const scale = Math.min(Math.max(old.scale * factor, MIN_SCALE), MAX_SCALE);
      const ratio = scale / old.scale;
      return { scale, x: px - (px - old.x) * ratio, y: py - (py - old.y) * ratio };
    });
  }, []);

  useImperativeHandle(
    ref,
    () => ({
      fit,
      zoomTo: (scale) => zoomAt(scale / viewRef.current.scale),
      zoomBy: (factor) => zoomAt(factor),
      visibleRect: () => {
        const box = container.current!;
        const { scale, x, y } = viewRef.current;
        const x0 = Math.max(Math.floor(-x / scale), 0);
        const y0 = Math.max(Math.floor(-y / scale), 0);
        const x1 = Math.min(Math.ceil((box.clientWidth - x) / scale), width);
        const y1 = Math.min(Math.ceil((box.clientHeight - y) / scale), height);
        if (x1 <= x0 || y1 <= y0) return null;
        return (x1 - x0) * (y1 - y0) > 0.85 * width * height ? null : [x0, y0, x1, y1];
      },
    }),
    [fit, zoomAt, width, height],
  );

  useLayoutEffect(fit, [fit]);
  useEffect(() => onZoom(view.scale), [view.scale, onZoom]);

  useEffect(() => {
    const observer = new ResizeObserver(() => fitted.current && fit());
    observer.observe(container.current!);
    return () => observer.disconnect();
  }, [fit]);

  // The mask canvas is owned by the editor, so strokes never pass through React.
  useLayoutEffect(() => {
    editor.canvas.className = 'absolute inset-0 size-full';
    maskSlot.current!.replaceChildren(editor.canvas);
  }, [editor]);

  // React attaches wheel listeners passively, so preventDefault needs a native listener.
  useEffect(() => {
    const element = container.current!;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      if (event.ctrlKey || event.metaKey) {
        const step = event.deltaMode === 1 ? event.deltaY * 16 : event.deltaY;
        zoomAt(Math.exp(-Math.max(Math.min(step, 60), -60) * 0.01), event.clientX, event.clientY);
      } else {
        const unit = event.deltaMode === 1 ? 16 : 1;
        fitted.current = false;
        setView((old) => ({ ...old, x: old.x - event.deltaX * unit, y: old.y - event.deltaY * unit }));
      }
    };
    // Safari reports trackpad pinches as proprietary gesture events instead of ctrl+wheel.
    let lastScale = 1;
    const onGestureStart = (event: Event) => {
      event.preventDefault();
      lastScale = 1;
    };
    const onGestureChange = (event: Event) => {
      event.preventDefault();
      const pinch = event as Event & { scale: number; clientX: number; clientY: number };
      zoomAt(pinch.scale / lastScale, pinch.clientX, pinch.clientY);
      lastScale = pinch.scale;
    };
    element.addEventListener('wheel', onWheel, { passive: false });
    element.addEventListener('gesturestart', onGestureStart);
    element.addEventListener('gesturechange', onGestureChange);
    return () => {
      element.removeEventListener('wheel', onWheel);
      element.removeEventListener('gesturestart', onGestureStart);
      element.removeEventListener('gesturechange', onGestureChange);
    };
  }, [zoomAt]);

  const toImage = (event: { clientX: number; clientY: number }) => {
    const box = container.current!.getBoundingClientRect();
    const { scale, x, y } = viewRef.current;
    return { x: (event.clientX - box.left - x) / scale, y: (event.clientY - box.top - y) / scale };
  };

  const moveCursor = (event: { clientX: number; clientY: number }) => {
    const box = container.current!.getBoundingClientRect();
    if (cursor.current) {
      cursor.current.style.translate = `${event.clientX - box.left}px ${event.clientY - box.top}px`;
    }
  };

  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    (document.activeElement as HTMLElement | null)?.blur?.();
    const point = toImage(event);
    const start = { x: event.clientX, y: event.clientY };
    const capture = () => container.current!.setPointerCapture(event.pointerId);

    if (event.button === 1 || spacePan || tool === 'pan') {
      capture();
      gesture.current = { mode: 'pan', ...start };
      setPanning(true);
      return;
    }
    if (tool === 'segment') {
      if (point.x < 0 || point.y < 0 || point.x >= width || point.y >= height) return;
      onPoint({ ...point, label: event.altKey || event.button === 2 ? 0 : 1 });
      return;
    }
    if (event.button !== 0) return;
    capture();
    if (tool === 'rect') {
      gesture.current = { mode: 'rect', ...point };
      setMarquee({ x0: point.x, y0: point.y, x1: point.x, y1: point.y });
      return;
    }
    const erase = tool === 'eraser' || event.altKey;
    gesture.current = { mode: erase ? 'erase' : 'paint', ...start };
    editor.stroke(point.x, point.y, brush, erase);
  };

  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    moveCursor(event);
    const active = gesture.current;
    if (!active) return;
    if (active.mode === 'pan') {
      const dx = event.clientX - active.x;
      const dy = event.clientY - active.y;
      active.x = event.clientX;
      active.y = event.clientY;
      fitted.current = false;
      setView((old) => ({ ...old, x: old.x + dx, y: old.y + dy }));
    } else if (active.mode === 'rect') {
      const point = toImage(event);
      setMarquee({ x0: active.x, y0: active.y, x1: point.x, y1: point.y });
    } else if (active.mode === 'split') {
      setSplit(Math.min(Math.max(toImage(event).x / width, 0), 1));
    } else {
      // Coalesced events carry the points between frames, which keeps fast strokes round.
      const events = event.nativeEvent.getCoalescedEvents?.() ?? [];
      for (const sample of events.length ? events : [event.nativeEvent]) {
        const point = toImage(sample);
        editor.stroke(point.x, point.y, brush, active.mode === 'erase');
      }
    }
  };

  const endGesture = (event: ReactPointerEvent<HTMLDivElement>) => {
    const active = gesture.current;
    gesture.current = null;
    setPanning(false);
    if (!active) return;
    if (active.mode === 'paint' || active.mode === 'erase') editor.endStroke();
    if (active.mode === 'rect') {
      setMarquee(null);
      if (event.type !== 'pointercancel') {
        const point = toImage(event);
        editor.rectangle(active.x, active.y, point.x, point.y, event.altKey);
      }
    }
  };

  const { scale, x, y } = view;
  const showResult = resultUrl !== null && !props.peek;
  const splitting = showResult && comparing;
  const painting = (tool === 'brush' || tool === 'eraser') && !spacePan;
  const pointerStyle = panning
    ? 'cursor-grabbing'
    : spacePan || tool === 'pan'
      ? 'cursor-grab'
      : painting
        ? 'cursor-none'
        : 'cursor-crosshair';
  const crisp = scale >= 3 ? 'pixelated' : 'auto';
  const splitX = x + split * width * scale;

  return (
    <div
      ref={container}
      className={`group/view relative size-full touch-none select-none overflow-hidden ${pointerStyle}`}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={endGesture}
      onPointerCancel={endGesture}
      onContextMenu={(event) => event.preventDefault()}
    >
      <div
        className="checker absolute left-0 top-0 origin-top-left"
        style={{ width, height, transform: `translate(${x}px, ${y}px) scale(${scale})`, imageRendering: crisp }}
      >
        <img src={props.baseUrl} alt="Source" draggable={false} className="absolute inset-0 size-full" />
        {resultUrl && (
          <img
            src={resultUrl}
            alt="Result"
            draggable={false}
            className="absolute inset-0 size-full"
            style={{
              visibility: showResult ? 'visible' : 'hidden',
              clipPath: splitting ? `inset(0 0 0 ${split * 100}%)` : undefined,
            }}
          />
        )}
        <div
          ref={maskSlot}
          className="absolute inset-0"
          style={{
            opacity: props.maskOpacity,
            visibility: props.maskView === 'overlay' && !props.peek ? 'visible' : 'hidden',
          }}
        />
        {props.proposalUrl && (
          <div
            className="absolute inset-0 bg-cyan opacity-55"
            style={{ mask: `url("${props.proposalUrl}") 0 0 / 100% 100% no-repeat` }}
          />
        )}
        {props.maskView === 'matte' && props.matteUrl && (
          <img src={props.matteUrl} alt="Mask matte" className="absolute inset-0 size-full bg-black" />
        )}
      </div>

      {marquee && (
        <div
          className="pointer-events-none absolute border border-ruby bg-ruby/25"
          style={{
            left: x + Math.min(marquee.x0, marquee.x1) * scale,
            top: y + Math.min(marquee.y0, marquee.y1) * scale,
            width: Math.abs(marquee.x1 - marquee.x0) * scale,
            height: Math.abs(marquee.y1 - marquee.y0) * scale,
          }}
        />
      )}

      {props.points.map((point, index) => (
        <span
          key={index}
          className={`pointer-events-none absolute flex size-4 -translate-1/2 items-center justify-center rounded-full border-2 border-pit text-xs font-bold leading-none text-pit ${
            point.label ? 'bg-cyan' : 'bg-ink'
          }`}
          style={{ left: x + point.x * scale, top: y + point.y * scale }}
        >
          {point.label ? '+' : '−'}
        </span>
      ))}

      {splitting && (
        <>
          <div
            role="slider"
            aria-label="Before and after divider"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(split * 100)}
            tabIndex={0}
            className="group absolute top-0 h-full w-6 -translate-x-1/2 cursor-ew-resize outline-none"
            style={{ left: splitX }}
            onPointerDown={(event) => {
              if (event.button !== 0) return;
              event.stopPropagation();
              container.current!.setPointerCapture(event.pointerId);
              gesture.current = { mode: 'split', x: 0, y: 0 };
            }}
            onKeyDown={(event) => {
              const step = event.key === 'ArrowLeft' ? -0.02 : event.key === 'ArrowRight' ? 0.02 : 0;
              if (step) {
                event.preventDefault();
                setSplit((old) => Math.min(Math.max(old + step, 0), 1));
              }
            }}
          >
            <div className="mx-auto h-full w-0.5 bg-ink shadow-[0_0_0_1px_rgb(0_0_0/0.4)]" />
            <div className="absolute left-1/2 top-1/2 flex h-9 w-5 -translate-1/2 items-center justify-center gap-0.5 rounded-full bg-ink group-focus-visible:outline-2 group-focus-visible:outline-cyan">
              <span className="h-3 w-px bg-faint" />
              <span className="h-3 w-px bg-faint" />
            </div>
          </div>
          <span
            className="pointer-events-none absolute top-3 -translate-x-full rounded bg-pit/80 px-2 py-0.5 text-xs"
            style={{ left: splitX - 14 }}
          >
            Before
          </span>
          <span
            className="pointer-events-none absolute top-3 rounded bg-pit/80 px-2 py-0.5 text-xs"
            style={{ left: splitX + 14 }}
          >
            After
          </span>
        </>
      )}

      <div
        ref={cursor}
        className={`pointer-events-none absolute left-0 top-0 ${painting ? 'opacity-0 group-hover/view:opacity-100' : 'hidden'}`}
      >
        <div
          className={`-translate-1/2 rounded-full border shadow-[0_0_0_1px_rgb(0_0_0/0.5)] ${
            tool === 'eraser' ? 'border-ink' : 'border-ruby'
          }`}
          style={{ width: Math.max(brush * scale, 3), height: Math.max(brush * scale, 3) }}
        />
      </div>
      {props.children}
    </div>
  );
});
