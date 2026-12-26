import type { InpaintParams, ModelInfo } from '../lib/api';
import { Checkbox, Disclosure, Segmented, Slider, TextField } from './ui';

export const DEFAULT_INPAINT: InpaintParams = {
  engine: 'auto',
  dilation: 6,
  feather: 6,
  blend: 'auto',
  prefill: true,
  prompt: '',
  negative_prompt: '',
  steps: 28,
  guidance: null,
  strength: 0.75,
  seed: 42,
};

export function EngineFields(props: {
  params: InpaintParams;
  models: ModelInfo[];
  onChange: (patch: Partial<InpaintParams>) => void;
}) {
  const { params, models, onChange } = props;
  const pro = params.engine === 'sdxl' || params.engine === 'flux';
  const model = models.find((item) => item.key === (params.engine === 'auto' ? 'lama' : params.engine));
  const guidance = params.guidance ?? (params.engine === 'flux' ? 30 : 6);

  return (
    <>
      <Segmented
        label="Method"
        value={pro ? 'pro' : params.engine}
        options={[
          { value: 'auto', label: 'Auto', title: 'Recovers the photo under see-through patterns, repaints the rest' },
          { value: 'lama', label: 'Fast', title: 'Always repaints: plain backgrounds, small text and logos' },
          { value: 'pro', label: 'Studio Pro', title: 'Repaints with diffusion: large objects and complex backgrounds' },
        ]}
        onChange={(value) => onChange({ engine: value === 'pro' ? 'sdxl' : (value as 'auto' | 'lama'), guidance: null })}
      />
      {params.engine === 'auto' && (
        <p className="text-xs text-dim">
          Recovers the real photo under a repeating see-through watermark. Anything else is repainted with Fast.
        </p>
      )}
      {pro && (
        <>
          <Segmented
            label="Model"
            value={params.engine}
            options={[
              { value: 'sdxl', label: 'SDXL' },
              { value: 'flux', label: 'FLUX Fill' },
            ]}
            onChange={(engine) => onChange({ engine, guidance: null })}
          />
          {params.engine === 'flux' && (
            <p className="rounded-md border border-line px-2.5 py-2 text-xs text-dim">
              FLUX [dev] is licensed for non-commercial use. For client or business work, use SDXL or buy a licence from
              Black Forest Labs.
            </p>
          )}
          <TextField
            label="What belongs behind it (optional)"
            placeholder="e.g. grey linen fabric, soft folds"
            rows={2}
            value={params.prompt}
            onChange={(prompt) => onChange({ prompt })}
          />
        </>
      )}
      {model && !model.downloaded && params.engine !== 'auto' && (
        <p className="text-xs text-dim">First use downloads {model.download_gb} GB. After that it works offline.</p>
      )}
      {pro && (
        <Disclosure title="Pro settings">
          <Slider label="Steps" min={8} max={50} value={params.steps} onChange={(steps) => onChange({ steps })} />
          <Slider
            label="Guidance"
            hint="How strictly the prompt is followed"
            min={1}
            max={params.engine === 'flux' ? 50 : 15}
            step={0.5}
            value={guidance}
            onChange={(value) => onChange({ guidance: value })}
          />
          {params.engine === 'sdxl' && (
            <>
              <TextField
                label="Avoid (optional)"
                placeholder="watermark, text, logo, blurry…"
                rows={2}
                value={params.negative_prompt}
                onChange={(negative_prompt) => onChange({ negative_prompt })}
              />
              <Checkbox
                label="Start from a Fast clean"
                hint="Runs LaMa first, so the model refines a clean base instead of the watermark"
                checked={params.prefill}
                onChange={(prefill) => onChange({ prefill })}
              />
              {params.prefill && (
                <Slider
                  label="Reinvention"
                  hint="Low stays close to the fast result, high invents new detail"
                  min={0.3}
                  max={1}
                  step={0.01}
                  value={params.strength}
                  onChange={(strength) => onChange({ strength })}
                />
              )}
            </>
          )}
          <Slider
            label="Variation"
            hint="A different number gives a different result"
            min={0}
            max={999}
            value={params.seed}
            onChange={(seed) => onChange({ seed })}
          />
        </Disclosure>
      )}
    </>
  );
}
