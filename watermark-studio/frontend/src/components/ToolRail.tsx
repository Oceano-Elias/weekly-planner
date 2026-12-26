import { Brush, Eraser, Hand, MousePointerClick, Redo2, SquareDashed, Undo2, type LucideIcon } from 'lucide-react';
import type { Tool } from './Viewport';

const TOOLS: { tool: Tool; label: string; keys: string; Icon: LucideIcon }[] = [
  { tool: 'brush', label: 'Brush', keys: 'B', Icon: Brush },
  { tool: 'eraser', label: 'Eraser', keys: 'E', Icon: Eraser },
  { tool: 'rect', label: 'Rectangle', keys: 'R', Icon: SquareDashed },
  { tool: 'segment', label: 'Click to select', keys: 'S', Icon: MousePointerClick },
  { tool: 'pan', label: 'Pan', keys: 'H', Icon: Hand },
];

export function ToolRail(props: {
  tool: Tool;
  canUndo: boolean;
  canRedo: boolean;
  onTool: (tool: Tool) => void;
  onUndo: () => void;
  onRedo: () => void;
}) {
  const base = 'flex size-9 items-center justify-center rounded-md transition-colors disabled:opacity-30';
  return (
    <nav aria-label="Tools" className="flex w-13 shrink-0 flex-col items-center gap-1 border-r border-line bg-panel py-2">
      {TOOLS.map(({ tool, label, keys, Icon }) => (
        <button
          key={tool}
          type="button"
          aria-label={label}
          aria-pressed={props.tool === tool}
          title={`${label} (${keys})`}
          onClick={() => props.onTool(tool)}
          className={`${base} ${props.tool === tool ? 'bg-ink text-pit' : 'text-dim hover:bg-raised hover:text-ink'}`}
        >
          <Icon size={18} strokeWidth={1.75} />
        </button>
      ))}
      <hr className="my-1 w-6 border-line" />
      <button
        type="button"
        aria-label="Undo"
        title="Undo (⌘Z)"
        disabled={!props.canUndo}
        onClick={props.onUndo}
        className={`${base} text-dim hover:bg-raised hover:text-ink`}
      >
        <Undo2 size={18} strokeWidth={1.75} />
      </button>
      <button
        type="button"
        aria-label="Redo"
        title="Redo (⇧⌘Z)"
        disabled={!props.canRedo}
        onClick={props.onRedo}
        className={`${base} text-dim hover:bg-raised hover:text-ink`}
      >
        <Redo2 size={18} strokeWidth={1.75} />
      </button>
    </nav>
  );
}
