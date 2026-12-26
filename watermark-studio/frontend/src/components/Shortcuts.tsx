import { useEffect, useRef } from 'react';
import { Button } from './ui';

const GROUPS: [string, [string, string][]][] = [
  [
    'Tools',
    [
      ['B', 'Brush'],
      ['E', 'Eraser'],
      ['R', 'Rectangle'],
      ['S', 'Click to select'],
      ['H', 'Pan'],
      ['Hold Space', 'Pan with any tool'],
      ['[  ]', 'Brush size'],
      ['⌥ drag', 'Erase with brush or rectangle'],
    ],
  ],
  [
    'Mask',
    [
      ['A', 'Auto-detect'],
      ['⌘Z  ⇧⌘Z', 'Undo, redo'],
      ['I', 'Invert mask'],
      ['⌫', 'Clear mask'],
      ['M', 'Overlay, matte, hidden'],
      ['⌥ click', 'Exclude area (click to select)'],
      ['Return', 'Add selection to mask'],
      ['Esc', 'Discard selection, cancel job'],
    ],
  ],
  [
    'View and output',
    [
      ['⌘Return', 'Remove'],
      ['C', 'Before / after slider'],
      ['Hold \\', 'Show the source'],
      ['K', 'Keep result and continue'],
      ['0', 'Fit to window'],
      ['1', 'Actual pixels'],
      ['+  −', 'Zoom'],
      ['⌘O  ⌘S', 'Open, export'],
    ],
  ],
];

export function Shortcuts({ onClose }: { onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => dialog.current?.showModal(), []);
  return (
    <dialog
      ref={dialog}
      onClose={onClose}
      onClick={(event) => event.target === dialog.current && dialog.current?.close()}
      className="m-auto max-w-4xl rounded-xl border border-line bg-panel p-0 text-ink backdrop:bg-black/60"
    >
      <div className="p-6">
        <div className="mb-5 flex items-center justify-between">
          <h2 className="text-base font-semibold">Keyboard shortcuts</h2>
          <Button tone="bare" onClick={() => dialog.current?.close()}>
            Close
          </Button>
        </div>
        <div className="grid gap-8 sm:grid-cols-3">
          {GROUPS.map(([title, rows]) => (
            <div key={title}>
              <h3 className="mb-2 text-dim">{title}</h3>
              <dl className="flex flex-col gap-1.5">
                {rows.map(([keys, label]) => (
                  <div key={keys} className="flex items-baseline gap-3">
                    <dt className="w-20 shrink-0 whitespace-pre font-mono text-xs">{keys}</dt>
                    <dd className="text-dim">{label}</dd>
                  </div>
                ))}
              </dl>
            </div>
          ))}
        </div>
      </div>
    </dialog>
  );
}
