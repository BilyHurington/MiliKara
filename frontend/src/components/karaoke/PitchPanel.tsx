// 音高曲线 / 音名叠加层的外观面板：参数在样式的 pitch 小节里，随样式自动保存。

import type { KaraokePitch, KaraokeStyle } from '@/lib/types';
import { PITCH_DEFAULTS } from '@/lib/types';
import { Segmented, SliderField, Switch } from '@/components/ui';
import { ColorField } from './StylePanel';

export function PitchPanel({ style, onChange }: {
  style: KaraokeStyle; onChange: (next: KaraokeStyle) => void;
}) {
  const pitch: KaraokePitch = { ...PITCH_DEFAULTS, ...style.pitch };
  const patch = (fn: (p: KaraokePitch) => void) => {
    const next = structuredClone(style);
    next.pitch = { ...PITCH_DEFAULTS, ...next.pitch };
    fn(next.pitch!);
    onChange(next);
  };

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between gap-3">
        <div>
          <div className="text-[13px] font-medium">显示音高曲线和音名</div>
          <div className="text-xs text-subtle">叠加到预览和生成的视频（不含 ASS 下载）</div>
        </div>
        <Switch checked={pitch.enabled} onChange={(v) => patch((p) => { p.enabled = v; })} ariaLabel="显示音高曲线和音名" />
      </div>
      <div className="space-y-1.5">
        <div className="text-[13px] font-medium">面板位置</div>
        <Segmented size="sm" label="面板位置" value={pitch.position} onChange={(v) => patch((p) => { p.position = v; })}
          options={[{ value: 'top', label: '顶部' }, { value: 'bottom', label: '底部' }]} />
      </div>
      <div className="flex flex-wrap gap-3">
        <ColorField label="曲线颜色" value={pitch.curve_color} onChange={(v) => patch((p) => { p.curve_color = v; })} />
        <ColorField label="音名颜色" value={pitch.note_color} onChange={(v) => patch((p) => { p.note_color = v; })} />
      </div>
      <SliderField name="音名字号" label={<span className="text-muted">音名字号</span>} value={pitch.note_size_pct}
        min={50} max={200} step={5} unit="%" onChange={(v) => patch((p) => { p.note_size_pct = v; })} />
      <SliderField name="曲线粗细" label={<span className="text-muted">曲线粗细</span>} value={pitch.curve_width}
        min={1} max={12} step={0.5} unit="px" onChange={(v) => patch((p) => { p.curve_width = v; })} />
      <SliderField name="面板高度" label={<span className="text-muted">面板高度</span>} value={pitch.height_pct}
        min={50} max={200} step={5} unit="%" onChange={(v) => patch((p) => { p.height_pct = v; })} />
      <SliderField name="面板不透明度" label={<span className="text-muted">面板不透明度</span>} value={pitch.opacity}
        min={0} max={100} step={5} unit="%" onChange={(v) => patch((p) => { p.opacity = v; })} />
      <div className="space-y-2">
        <Switch checked={pitch.show_grid} onChange={(v) => patch((p) => { p.show_grid = v; })} label="八度刻度线和 C 标记" />
        <Switch checked={pitch.show_hz} onChange={(v) => patch((p) => { p.show_hz = v; })} label="音名旁显示频率（Hz）" />
      </div>
      <p className="text-xs text-subtle">
        优先分析当前有效的人声分轨；没有时改用原曲并提示。曲线展示全曲音高，播放时标注估算音名（如 E6、G6）；和声或伴奏可能造成误判。
      </p>
    </div>
  );
}
