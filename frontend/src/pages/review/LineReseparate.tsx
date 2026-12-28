// Re-separate just the selected lyric line's audio (no manual range) and apply it to the stems.

import { Play, Scissors } from 'lucide-react';
import { useState } from 'react';
import { player } from '@/audio/player';
import { revealOnWaveform } from '@/audio/waveformRef';
import { api } from '@/lib/api';
import { fmtMs } from '@/lib/format';
import type { Job } from '@/lib/types';
import { isOpenProject, ppath, refreshProject, run, trackJob, useApp, useJob, useView } from '@/store/app';
import { Badge, Button, Callout, Progress, Select } from '@/components/ui';
import { HelpButton } from '@/components/guide/Help';
import type { LineStats } from './helpers';

type Source = 'instrumental' | 'original' | 'vocals';

const SOURCE_LABEL: Record<Source, string> = {
  instrumental: '伴奏（清理残留人声）',
  original: '原曲（重新分离整段）',
  vocals: '人声（清理人声里的残留）',
};

export function LineReseparate({ resultId, targets }: { resultId: string; targets: LineStats[] }) {
  const info = useApp((s) => s.info);
  const view = useView()!;
  const job = useJob('line-reseparate');
  const busy = !!job && (job.status === 'queued' || job.status === 'running');
  const presets = info?.separation_presets ?? [];
  const [source, setSource] = useState<Source>('instrumental');
  const [preset, setPreset] = useState(
    presets.find((p) => p.name === 'melband-roformer')?.name ?? presets[0]?.name ?? 'melband-roformer');
  const available = info?.separation_available ?? false;
  const stems = !!view.audio.vocals?.available && !!view.audio.instrumental?.available;
  const runnable = targets.filter((t): t is LineStats & { start: number; end: number } =>
    t.start !== null && t.end !== null && t.start >= 0 && t.end - t.start >= 20);
  const stat = runnable[0] ?? targets[0];
  if (!stat) return <Callout tone="info">请选择歌词行</Callout>;
  const skipped = targets.length - runnable.length;
  const multi = runnable.length > 1;
  const totalMs = runnable.reduce((n, t) => n + (t.end - t.start), 0);
  const kept = runnable.filter((t) => t.line.keep_vocal);
  const runStart = runnable.length ? Math.min(...runnable.map((t) => t.start)) : null;
  const runEnd = runnable.length ? Math.max(...runnable.map((t) => t.end)) : null;
  const range: [number, number] | null = runnable.length && stat.start !== null && stat.end !== null
    ? [stat.start, stat.end]
    : null;

  const start = () => run(async () => {
    const ids = runnable.map((t) => t.line.id);
    const j = await api.post<Job>(ppath('/lines/reseparate'), {
      result_id: resultId, line_ids: ids, source, preset, device: 'auto',
      expected_spans: Object.fromEntries(runnable.map((t) => [t.line.id, [t.start, t.end]])),
    });
    trackJob(j, { label: ids.length > 1 ? `二次分离 ${ids.length} 行` : '二次分离', onDone: (d) => {
      if (!isOpenProject(d.project_id)) return;
      return refreshProject();
    } });
  }, '无法开始二次分离');

  const playLine = (start: number, end: number) => {
    revealOnWaveform(start, end);
    player.playRange(start, end, { loop: true, padMs: 250 });
  };

  return (
    <div className="space-y-3.5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1 basis-64">
          <div className="text-[11px] font-medium tracking-[0.08em] text-subtle">
            {multi ? `已选 ${runnable.length} 行` : `第 ${stat.index + 1} 行`}
          </div>
          <div className="mt-1 text-[17px] leading-6 font-semibold tracking-[-0.01em]">
            {multi ? `共 ${fmtMs(totalMs)} 的声音，逐行用各自的歌词时间` : stat.line.text}
          </div>
          <div className="tabular mt-0.5 font-mono text-[11px] text-subtle">
            {multi
              ? `${runnable.length} 段${runStart !== null && runEnd !== null ? ` · ${fmtMs(runStart)} – ${fmtMs(runEnd)}` : ''}`
              : range ? `${fmtMs(range[0])} – ${fmtMs(range[1])}` : '该行没有时间，无法二次分离'}
          </div>
        </div>
        {!multi && <Button size="sm" variant="secondary" icon={<Play className="size-3.5 fill-current" />}
          onClick={() => range && playLine(...range)} disabled={!range}>
          循环试听整行
        </Button>}
      </div>
      {multi && <div className="max-h-40 space-y-1 overflow-auto">
        {runnable.map((t) => <div key={t.line.id} className="flex items-center justify-between gap-2 text-xs">
          <span className="truncate">第 {t.index + 1} 行 · {t.line.text}</span>
          <span className="ml-auto shrink-0 font-mono">{fmtMs(t.start)} – {fmtMs(t.end)}</span>
          <Button size="xs" variant="secondary" onClick={() => playLine(t.start, t.end)}>循环试听整行</Button>
        </div>)}
      </div>}

      <div className="space-y-1 text-[12.5px] text-muted">
        <div className="flex items-center gap-2">
          <span>
            {multi
              ? <>对勾选的 <b className="text-fg">每一行</b>取它自己的时间重新分离，<b className="text-fg">一次运行、一次写入分轨</b>。</>
              : <>只对<b className="text-fg">这一行</b>的音频重新跑一次分离，完成后直接更新分轨，不用手动选区间。</>}
          </span>
          <HelpButton k="review.reseparate" />
        </div>
        <p className="text-[11.5px] leading-5 text-subtle">
          伴奏里有没消干净的人声：输入音轨选“伴奏”；想把误分到伴奏里的声音拿回人声：也选“伴奏”，模型会把这段重新分开。
          改完后把底部播放器切到刚处理的那条音轨（<b className="text-fg">伴奏</b>；清理的是人声分轨就切到<b className="text-fg">人声</b>），再用“循环试听整行”确认。
          {multi && <> 模型对每行各跑一次，行数多时总时长按行累加。</>}
        </p>
      </div>

      {!available && <Callout tone="warn" title="未安装分离组件">请先在设置里安装分离组件并重启服务。</Callout>}
      {available && !stems && <Callout tone="info">请先在“注音与分离”里完成全曲分离。</Callout>}
      {skipped > 0 && (
        <Callout tone="info" title={`跳过 ${skipped} 行`}>
          这些行缺少有效对齐时间，或时长不足 20 毫秒。
        </Callout>
      )}
      {kept.length === 1 && (
        <Callout tone="warn" title="有 1 行标记了“不参与分离”">
          伴奏试听 / 导出会在这行保留原曲声音，所以这里重新分离的效果会被覆盖。要清理这里的人声，请先在“音频与歌词”取消这行的“不参与分离”。
        </Callout>
      )}
      {kept.length > 1 && (
        <Callout tone="warn" title={`其中 ${kept.length} 行标记了“不参与分离”`}>
          伴奏试听 / 导出会在这些行保留原曲声音，所以这里重新分离的效果会被覆盖。要清理它们的人声，请先在“音频与歌词”取消这些行的“不参与分离”。
        </Callout>
      )}

      <div className="grid gap-3 sm:grid-cols-2">
        <label className="space-y-1 text-xs text-muted">
          <span>输入音轨</span>
          <Select value={source} disabled={busy} onChange={(e) => setSource(e.target.value as Source)} aria-label="输入音轨">
            {(Object.keys(SOURCE_LABEL) as Source[]).map((s) => <option key={s} value={s}>{SOURCE_LABEL[s]}</option>)}
          </Select>
        </label>
        <label className="space-y-1 text-xs text-muted">
          <span>分离模型</span>
          <Select value={preset} disabled={busy} onChange={(e) => setPreset(e.target.value)} aria-label="分离模型">
            {presets.map((p) => <option key={p.name} value={p.name}>{p.name}</option>)}
          </Select>
        </label>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary" size="sm" icon={<Scissors className="size-3.5" />}
          loading={busy} disabled={!available || !stems || !runnable.length || busy} onClick={start}
          disabledReason={!available ? '未安装分离组件' : !stems ? '请先完成全曲分离'
            : !runnable.length ? '所选行都没有时间' : null}>
          {multi ? `二次分离所选 ${runnable.length} 行` : '开始二次分离'}
        </Button>
        <span className="text-[11.5px] text-subtle">
          {multi
            ? '每行 1.2 秒上下文；一次运行、一次写入分轨，可再次运行换模型'
            : '自动 · 1.2 秒上下文，结果直接写入分轨，可再次运行换模型'}
        </span>
      </div>

      {job && (
        <div className={job.status === 'failed' ? 'rounded-lg border border-danger/40 bg-danger-soft px-3.5 py-2.5' : 'rounded-lg border border-line bg-surface-2/40 px-3.5 py-2.5'}>
          <div className="flex items-center gap-2 text-[13px]">
            <span className="font-medium">二次分离{multi ? ` · ${runnable.length} 行` : ''}</span>
            <Badge tone={{ queued: 'neutral', running: 'accent', succeeded: 'ok', failed: 'danger', cancelled: 'neutral' }[job.status] as any}>
              {{ queued: '排队中', running: '运行中', succeeded: '完成', failed: '失败', cancelled: '已取消' }[job.status]}
            </Badge>
            {busy && <span className="tabular text-xs text-muted">{Math.round(job.progress * 100)}%</span>}
          </div>
          {busy && <Progress value={job.progress} className="mt-2" label="二次分离进度" />}
          <div className={job.status === 'failed' ? 'mt-1.5 text-xs text-danger' : 'mt-1.5 text-xs text-muted'}>
            {job.status === 'failed' ? `失败原因：${job.error ?? job.message}` : job.message}
          </div>
        </div>
      )}
    </div>
  );
}
