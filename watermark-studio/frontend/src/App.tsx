import { Keyboard } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { BatchView } from './components/BatchView';
import { Editor } from './components/Editor';
import { Shortcuts } from './components/Shortcuts';
import { Button } from './components/ui';
import { api, type SystemInfo } from './lib/api';
import type { MaskEditor } from './lib/maskEditor';

const DEVICE: Record<string, string> = { mps: 'Metal', cpu: 'CPU only', cuda: 'CUDA' };

export function App() {
  const [tab, setTab] = useState<'editor' | 'batch'>('editor');
  const [system, setSystem] = useState<SystemInfo | null>(null);
  const [offline, setOffline] = useState(false);
  const [editor, setEditor] = useState<MaskEditor | null>(null);
  const [help, setHelp] = useState(false);

  const refresh = useCallback(async () => {
    try {
      setSystem(await api.system());
      setOffline(false);
    } catch {
      setOffline(true);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const timer = setInterval(() => void refresh(), 3000);
    return () => clearInterval(timer);
  }, [refresh]);

  const showHelp = useCallback(() => setHelp(true), []);
  const memory = system?.memory;
  const labels = system?.loaded.map((key) => system.models.find((model) => model.key === key)?.label ?? key) ?? [];

  return (
    <div className="flex h-full select-none flex-col">
      <header className="flex h-12 shrink-0 items-center gap-4 border-b border-line bg-panel px-4">
        <span className="flex items-center gap-2 font-semibold">
          <span aria-hidden className="flex size-4 overflow-hidden rounded-[3px]">
            <span className="w-1/2 bg-ruby" />
            <span className="w-1/2 bg-ink" />
          </span>
          Cleanplate
        </span>
        <div role="tablist" className="flex gap-1">
          {(['editor', 'batch'] as const).map((item) => (
            <button
              key={item}
              type="button"
              role="tab"
              aria-selected={tab === item}
              onClick={() => setTab(item)}
              className={`h-7 rounded-md px-3 transition-colors ${
                tab === item ? 'bg-hover text-ink' : 'text-dim hover:text-ink'
              }`}
            >
              {item === 'editor' ? 'Editor' : 'Batch'}
            </button>
          ))}
        </div>
        <div className="ml-auto flex items-center gap-3 text-xs text-dim">
          {offline && <span className="text-ruby">Not responding. Is Cleanplate still running in Terminal?</span>}
          {memory && !offline && (
            <>
              <span title={labels.length ? `In memory: ${labels.join(', ')}` : 'No models in memory'}>
                {DEVICE[system.device] ?? system.device}
                <span className="ml-2 font-mono tabular-nums">
                  {(system.device === 'cpu' ? memory.process_gb : memory.gpu_gb).toFixed(1)} / {memory.budget_gb} GB
                </span>
              </span>
              {labels.length > 0 && (
                <Button
                  tone="bare"
                  className="h-7 px-2 text-xs"
                  disabled={system.active_jobs > 0}
                  title={`Unloads ${labels.join(', ')}`}
                  onClick={() => void api.unload().then(() => setTimeout(() => void refresh(), 600))}
                >
                  Free memory
                </Button>
              )}
            </>
          )}
          <Button tone="bare" className="h-7 px-2" aria-label="Keyboard shortcuts" title="Shortcuts (?)" onClick={showHelp}>
            <Keyboard size={16} />
          </Button>
        </div>
      </header>

      {/* Both stay mounted: switching tabs must not lose a mask or a running batch. */}
      <div className={tab === 'editor' ? 'flex min-h-0 flex-1' : 'hidden'}>
        <Editor active={tab === 'editor'} system={system} onEditor={setEditor} onHelp={showHelp} />
      </div>
      <div className={tab === 'batch' ? 'flex min-h-0 flex-1' : 'hidden'}>
        <BatchView system={system} editor={editor} />
      </div>
      {help && <Shortcuts onClose={() => setHelp(false)} />}
    </div>
  );
}
