// Optional vocal separation. Failures are reported, never silently replaced
// by the original; stems keep the original timeline (sync report shown).

import { AudioLines, Check, Cpu, Plus, Repeat, Scissors, Trash2, X } from 'lucide-react';
import { useEffect, useState } from 'react';
import { player } from '@/audio/player';
import { revealOnWaveform } from '@/audio/waveformRef';
import { api } from '@/lib/api';
import { cn, fmtMs, ROLE_LABEL } from '@/lib/format';
import type { AudioAsset, Job } from '@/lib/types';
import { usePlayhead } from '@/audio/player';
import { cancelJob, isOpenProject, ppath, refreshProject, run, trackJob, useApp, useJob, useProject, useView } from '@/store/app';
import { Badge, Button, Callout, Card, CardBody, CardHeader, ConfirmButton, Progress, Segmented } from '@/components/ui';
import { DiagnosticsButton } from '@/components/DiagnosticsButton';
import { HelpButton } from '@/components/guide/Help';

type RangeSource = 'original' | 'vocals' | 'instrumental';
interface RangeDraft { id: number; start_ms: number; end_ms: number; source: RangeSource; preset: string }
interface RangePreview {
  preview_id: string;
  device: 'auto' | 'cpu';
  base_sha256: Record<RangeSource, string>;
  entries: { start_ms: number; end_ms: number; source: RangeSource; preset: string; report?: Record<string, unknown> }[];
}

export function SeparationCard() {
  const project = useProject()!;
  const view = useView()!;
  const info = useApp((s) => s.info);
  const playheadMs = usePlayhead();
  const job = useJob('separate');
  const running = job && (job.status === 'queued' || job.status === 'running');
  const rangeJob = useJob('separation-range-preview');
  const applyRangeJob = useJob('separation-range-apply');
  const rangeRunning = [rangeJob, applyRangeJob].some((j) => j?.status === 'queued' || j?.status === 'running');
  const presets = info?.separation_presets ?? [];
  const [preset, setPreset] = useState(
    presets.find((p) => p.name === 'karaoke-roformer')?.name ?? presets[0]?.name ?? 'karaoke-roformer');
  const [device, setDevice] = useState<'auto' | 'cpu'>('auto');
  const original = project.audio.find((a) => a.role === 'original');
  const durationMs = original?.duration_ms ?? 0;
  const [ranges, setRanges] = useState<RangeDraft[]>(() => [{
    id: 1, start_ms: 0, end_ms: Math.min(5000, durationMs),
    source: 'original', preset: presets[0]?.name ?? 'melband-roformer',
  }]);
  const [rangePreview, setRangePreview] = useState<RangePreview | null>(null);
  const [appliedPreviewId, setAppliedPreviewId] = useState<string | null>(null);
  const currentStems = !!view.audio.vocals?.available && !view.audio.vocals?.outdated
    && !!view.audio.instrumental?.available && !view.audio.instrumental?.outdated;
  const hasOriginal = project.audio.some((a) => a.role === 'original');
  const stems = project.audio.filter((a) => a.role === 'vocals' || a.role === 'instrumental');
  const available = info?.separation_available ?? false;

  useEffect(() => {
    setRangePreview(null);
    setAppliedPreviewId(null);
    setRanges([{
      id: 1, start_ms: 0, end_ms: Math.min(5000, durationMs),
      source: 'original', preset: presets[0]?.name ?? 'melband-roformer',
    }]);
  }, [project.id, original?.id, durationMs]);

  const invalidatePreview = () => setRangePreview(null);
  const patchRange = (id: number, patch: Partial<RangeDraft>) => {
    invalidatePreview();
    setRanges((current) => current.map((item) => item.id === id ? { ...item, ...patch } : item));
  };
  const validRanges = ranges.length > 0 && ranges.every((item) =>
    Number.isInteger(item.start_ms) && Number.isInteger(item.end_ms)
    && item.start_ms >= 0 && item.end_ms > item.start_ms && item.end_ms <= durationMs
    && !!item.preset);

  useEffect(() => {
    const output = rangeJob?.status === 'succeeded' ? rangeJob.output as RangePreview | null : null;
    const alreadyApplied = applyRangeJob?.status === 'succeeded'
      && (applyRangeJob.output as { preview_id?: string } | null)?.preview_id === output?.preview_id;
    if (!output?.preview_id || !Array.isArray(output.entries)) return;
    const currentHashes = Object.fromEntries(project.audio.map((asset) => [asset.role, asset.sha256]));
    const sameBase = output.base_sha256?.original === currentHashes.original
      && output.base_sha256?.vocals === currentHashes.vocals
      && output.base_sha256?.instrumental === currentHashes.instrumental;
    const matches = sameBase && output.preview_id !== appliedPreviewId && !alreadyApplied
      && output.device === device && output.entries.length === ranges.length
      && output.entries.every((entry, index) => {
        const draft = ranges[index];
        return draft && entry.start_ms === draft.start_ms && entry.end_ms === draft.end_ms
          && entry.source === draft.source && entry.preset === draft.preset;
      });
    setRangePreview(matches ? output : null);
  }, [rangeJob, applyRangeJob, ranges, device, appliedPreviewId, project.audio]);

  const start = () => run(async () => {
    const j = await api.post<Job>(ppath('/separate'), { preset, device });
    setRangePreview(null);
    trackJob(j, { label: '人声分离', onDone: (d) => {
      if (!isOpenProject(d.project_id)) return;
      if (d.status === 'succeeded') setRangePreview(null);
      return refreshProject();
    } });
  }, '无法开始分离');

  const startRangePreview = () => run(async () => {
    const j = await api.post<Job>(ppath('/separation-ranges/preview'), {
      device, items: ranges.map(({ start_ms, end_ms, source, preset: itemPreset }) =>
        ({ start_ms, end_ms, source, preset: itemPreset })),
    });
    setRangePreview(null);
    setAppliedPreviewId(null);
    trackJob(j, { label: '区间二次分离' });
  }, '无法开始区间二次分离');

  const applyRanges = () => rangePreview && run(async () => {
    const j = await api.post<Job>(ppath('/separation-ranges/apply'), { preview_id: rangePreview.preview_id });
    trackJob(j, { label: '应用区间分离', onDone: (d) => {
      if (!isOpenProject(d.project_id)) return;
      if (d.status === 'succeeded') {
        setAppliedPreviewId(rangePreview.preview_id);
        setRangePreview(null);
        return refreshProject();
      }
    } });
  }, '无法应用区间分离');

  return (
    <Card>
      <CardHeader
        icon={<Scissors className="size-4" />}
        title="人声分离"
        help={<HelpButton k="enhance.separation" />}
        description="可选：分出人声和伴奏，用来对齐、试听，以及做伴唱 / 降低人声的视频。"
        actions={
          <Button variant="primary" size="sm" icon={<Scissors className="size-4" />} loading={!!running}
            disabled={!available || !hasOriginal || !!running || rangeRunning} onClick={start}
            disabledReason={!available ? '未安装分离组件（见下方说明）' : !hasOriginal ? '请先在“音频与歌词”中上传原曲' : null}>
            开始分离
          </Button>
        }
      />
      <CardBody className="space-y-4">
        {!available && (
          <Callout tone="warn" title="未安装分离组件">
            安装可选依赖后重启服务：
            <code className="mt-1 block rounded-md bg-surface px-2 py-1 font-mono text-xs">uv pip install -e ".[separation]"</code>
          </Callout>
        )}
        {!hasOriginal && <Callout tone="info">请先在“音频与歌词”中上传原曲。</Callout>}

        <div className="flex flex-wrap items-center gap-3 text-[13px]">
          <span className="font-medium text-muted">运行设备</span>
          <Segmented<'auto' | 'cpu'>
            size="sm" label="运行设备"
            value={device}
            onChange={(value) => { setDevice(value); invalidatePreview(); }}
            options={[
              { value: 'auto', label: '自动（GPU / MPS）', title: '有 GPU 或 Apple 芯片时使用它，速度最快', disabled: !!running || rangeRunning },
              { value: 'cpu', label: '仅 CPU', title: '更慢，但可避开个别环境下的 GPU 问题', disabled: !!running || rangeRunning },
            ]}
          />
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          {presets.map((p) => {
            const on = preset === p.name;
            return (
              <button
                key={p.name}
                type="button"
                onClick={() => setPreset(p.name)}
                disabled={!!running || rangeRunning}
                className={cn('focus-ring rounded-xl border p-3.5 text-left transition disabled:opacity-60',
                  on ? 'border-accent bg-accent-soft/60 ring-1 ring-accent' : 'border-line hover:border-line-strong hover:bg-surface-2')}
              >
                <div className="flex items-center gap-2">
                  <Cpu className={cn('size-4', on ? 'text-accent' : 'text-muted')} />
                  <span className="text-[13px] font-semibold">{p.name}</span>
                  <Badge tone="neutral">{p.architecture}</Badge>
                  {on && <Check className="ml-auto size-4 text-accent" />}
                </div>
                <p className="mt-1.5 text-xs leading-5 text-muted">{p.notes}</p>
                <p className="mt-1 truncate font-mono text-[11px] text-subtle" title={p.model_filename}>{p.model_filename}</p>
                <p className="mt-1 text-[11px] text-subtle">{p.license_note}</p>
              </button>
            );
          })}
        </div>

        {job && <JobStatus job={job} />}
        {rangeJob && <JobStatus job={rangeJob} title="区间二次分离" progressLabel="区间处理进度" />}
        {applyRangeJob && <JobStatus job={applyRangeJob} title="应用区间分离" progressLabel="分轨更新进度" />}

        <div>
          <div className="mb-2 flex items-center gap-2 text-[13px] font-medium"><AudioLines className="size-4 text-muted" />现有分轨</div>
          {stems.length === 0 ? (
            <p className="text-[13px] text-subtle">还没有人声 / 伴奏分轨。也可以在“音频与歌词”中导入已有的同源分轨。</p>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2">
              {stems.map((a) => <StemTile key={a.id} asset={a} outdated={!!view.audio[a.role as 'vocals']?.outdated} />)}
            </div>
          )}
        </div>

        <section className="space-y-3 border-t border-line pt-4">
          <div>
            <h3 className="text-[13px] font-semibold">按区间二次分离</h3>
            <p className="mt-1 text-xs leading-5 text-muted">
              适合修正漏消的人声：选择时间段、输入音轨和模型，先试听，再覆盖目标分轨。输入原曲会更新区间内的人声和伴奏；
              输入人声或伴奏时只更新对应分轨，区间外保留首次分离结果，原曲不变。
              多个区间可重叠；按列表顺序应用，后面的区间覆盖前面的区间。
            </p>
          </div>
          {!currentStems && <Callout tone="info">请先完成全曲分离，生成当前的人声和伴奏分轨后再调整。</Callout>}
          {ranges.map((item, index) => (
            <RangeEditor
              key={item.id}
              item={item}
              index={index}
              durationMs={durationMs}
              playheadMs={playheadMs}
              presets={presets}
              disabled={!available || !currentStems || rangeRunning}
              onChange={(patch) => patchRange(item.id, patch)}
              onRemove={() => {
                invalidatePreview();
                setRanges((current) => current.filter((entry) => entry.id !== item.id));
              }}
              canRemove={ranges.length > 1}
              preview={rangePreview}
            />
          ))}
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="soft" icon={<Plus className="size-3.5" />}
              disabled={!hasOriginal || !currentStems || rangeRunning || ranges.length >= 20}
              onClick={() => {
                invalidatePreview();
                setRanges((current) => [...current, {
                  id: Math.max(0, ...current.map((item) => item.id)) + 1,
                  start_ms: 0, end_ms: Math.min(5000, durationMs), source: 'original',
                  preset: presets[0]?.name ?? 'melband-roformer',
                }]);
              }}>
              添加区间
            </Button>
            <Button size="sm" variant="primary" icon={<Scissors className="size-3.5" />}
              disabled={!available || !currentStems || !validRanges || rangeRunning}
              loading={rangeJob?.status === 'queued' || rangeJob?.status === 'running'}
              onClick={startRangePreview}>
              处理并试听所有区间
            </Button>
            {rangePreview && (
              <Button size="sm" variant="primary" icon={<Check className="size-3.5" />}
                disabled={rangeRunning} loading={applyRangeJob?.status === 'queued' || applyRangeJob?.status === 'running'}
                onClick={applyRanges}>
                应用并更新目标分轨
              </Button>
            )}
          </div>
          {!available && <p className="text-xs text-subtle">未安装分离组件，无法进行局部二次分离。</p>}
        </section>
      </CardBody>
    </Card>
  );
}

function JobStatus({ job, title = '分离任务', progressLabel = '人声分离进度' }: {
  job: Job; title?: string; progressLabel?: string;
}) {
  const live = job.status === 'queued' || job.status === 'running';
  return (
    <div className={cn('rounded-xl border px-4 py-3', job.status === 'failed' ? 'border-danger/40 bg-danger-soft' : 'border-line bg-surface-2/60')}>
      <div className="flex items-center gap-2 text-[13px]">
        <span className="font-medium">{title}</span>
        <Badge tone={{ queued: 'neutral', running: 'accent', succeeded: 'ok', failed: 'danger', cancelled: 'neutral' }[job.status] as any}>
          {{ queued: '排队中', running: '运行中', succeeded: '完成', failed: '失败', cancelled: '已取消' }[job.status]}
        </Badge>
        {live && <span className="tabular text-xs text-muted">{Math.round(job.progress * 100)}%</span>}
        {live && (
          <span className="ml-auto">
            <ConfirmButton size="xs" variant="ghost" icon={<X className="size-3.5" />} question="取消分离？已完成的部分会丢弃"
              confirmLabel="取消分离" keepLabel="继续" onConfirm={() => void run(() => cancelJob(job.id))}>取消</ConfirmButton>
          </span>
        )}
      </div>
      {live && <Progress value={job.progress} className="mt-2" label={progressLabel} />}
      <div className={cn('mt-1.5 text-xs break-words', job.status === 'failed' ? 'text-danger' : 'text-muted')}>
        {job.status === 'failed' ? `失败原因：${job.error ?? job.message}（不会自动回退为原曲）` : job.message}
      </div>
      {job.status === 'failed' && <div className="mt-1"><DiagnosticsButton jobId={job.id} /></div>}
    </div>
  );
}

function RangeEditor({ item, index, durationMs, playheadMs, presets, disabled, onChange, onRemove, canRemove, preview }: {
  item: RangeDraft; index: number; durationMs: number; playheadMs: number;
  presets: { name: string }[]; disabled: boolean;
  onChange: (patch: Partial<RangeDraft>) => void; onRemove: () => void; canRemove: boolean;
  preview: RangePreview | null;
}) {
  const previewEntry = preview?.entries[index];
  const matchesPreview = previewEntry && previewEntry.start_ms === item.start_ms && previewEntry.end_ms === item.end_ms
    && previewEntry.source === item.source && previewEntry.preset === item.preset;
  const setStart = (value: number) => onChange({ start_ms: Math.max(0, Math.min(durationMs, Math.min(value, item.end_ms - 1))) });
  const setEnd = (value: number) => onChange({ end_ms: Math.max(item.start_ms + 1, Math.min(durationMs, value)) });
  const takeStart = () => {
    const start_ms = Math.max(0, Math.min(Math.max(0, durationMs - 1), Math.round(playheadMs)));
    const span = Math.max(1, item.end_ms - item.start_ms);
    const end_ms = start_ms < item.end_ms ? item.end_ms : Math.min(durationMs, start_ms + span);
    onChange({ start_ms, end_ms });
  };
  const takeEnd = () => {
    const end_ms = Math.max(1, Math.min(durationMs, Math.round(playheadMs)));
    const span = Math.max(1, item.end_ms - item.start_ms);
    const start_ms = end_ms > item.start_ms ? item.start_ms : Math.max(0, end_ms - span);
    onChange({ start_ms, end_ms });
  };
  const rangeUrl = (role: 'vocals' | 'instrumental') => ppath(
    `/separation-ranges/${preview!.preview_id}/${index}/${role}`);

  return (
    <div className="rounded-xl border border-line bg-surface-2/50 p-3">
      <div className="flex items-center gap-2">
        <span className="text-xs font-semibold">区间 {index + 1}</span>
        <Button size="xs" variant="ghost" icon={<Repeat className="size-3.5" />}
          disabled={disabled || item.end_ms - item.start_ms < 20}
          aria-label={`循环播放区间 ${index + 1}`}
          onClick={() => {
            revealOnWaveform(item.start_ms, item.end_ms);
            player.playRange(item.start_ms, item.end_ms, { loop: true });
          }}>
          循环播放
        </Button>
        {canRemove && <Button size="xs" variant="ghost" icon={<Trash2 className="size-3.5" />}
          disabled={disabled} onClick={onRemove}>删除</Button>}
      </div>
      <div className="mt-3 grid gap-3 md:grid-cols-2">
        <div className="space-y-1 text-xs text-muted">
          <span className="flex items-center justify-between">开始时间（ms）<span className="tabular text-subtle">{fmtMs(item.start_ms)}</span></span>
          <input type="number" min={0} max={durationMs} step={1} value={item.start_ms}
            aria-label={`区间 ${index + 1} 开始时间（ms）`} disabled={disabled}
            onChange={(event) => setStart(Number(event.target.value))}
            className="w-full rounded-md border border-line bg-surface px-2 py-1.5 text-foreground" />
          <div className="flex flex-wrap gap-1">
            <Button size="xs" variant="soft" disabled={disabled} onClick={takeStart}>取播放头</Button>
            {[-100, -50, -10, 10, 50, 100].map((delta) => (
              <Button key={delta} size="xs" variant="ghost" disabled={disabled}
                aria-label={`区间 ${index + 1} 开始时间 ${delta > 0 ? '+' : '−'}${Math.abs(delta)} ms`}
                onClick={() => setStart(item.start_ms + delta)}>
                {delta > 0 ? '+' : '−'}{Math.abs(delta)} ms
              </Button>
            ))}
          </div>
        </div>
        <div className="space-y-1 text-xs text-muted">
          <span className="flex items-center justify-between">结束时间（ms）<span className="tabular text-subtle">{fmtMs(item.end_ms)}</span></span>
          <input type="number" min={0} max={durationMs} step={1} value={item.end_ms}
            aria-label={`区间 ${index + 1} 结束时间（ms）`} disabled={disabled}
            onChange={(event) => setEnd(Number(event.target.value))}
            className="w-full rounded-md border border-line bg-surface px-2 py-1.5 text-foreground" />
          <div className="flex flex-wrap gap-1">
            <Button size="xs" variant="soft" disabled={disabled} onClick={takeEnd}>取播放头</Button>
            {[-100, -50, -10, 10, 50, 100].map((delta) => (
              <Button key={delta} size="xs" variant="ghost" disabled={disabled}
                aria-label={`区间 ${index + 1} 结束时间 ${delta > 0 ? '+' : '−'}${Math.abs(delta)} ms`}
                onClick={() => setEnd(item.end_ms + delta)}>
                {delta > 0 ? '+' : '−'}{Math.abs(delta)} ms
              </Button>
            ))}
          </div>
        </div>
        <label className="space-y-1 text-xs text-muted">
          <span>输入音轨</span>
          <select value={item.source} disabled={disabled} onChange={(event) => onChange({ source: event.target.value as RangeSource })}
            className="w-full rounded-md border border-line bg-surface px-2 py-2 text-foreground">
            <option value="original">原曲</option>
            <option value="vocals">人声</option>
            <option value="instrumental">伴奏</option>
          </select>
        </label>
        <label className="space-y-1 text-xs text-muted">
          <span>分离模型</span>
          <select value={item.preset} disabled={disabled} onChange={(event) => onChange({ preset: event.target.value })}
            className="w-full rounded-md border border-line bg-surface px-2 py-2 text-foreground">
            {presets.map((preset) => <option key={preset.name} value={preset.name}>{preset.name}</option>)}
          </select>
        </label>
      </div>
      {matchesPreview && preview && (
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          {(['vocals', 'instrumental'] as const).map((role) => (
            <label key={role} className="space-y-1 text-xs text-muted">
              <span>{role === 'vocals' ? '试听：人声' : '试听：伴奏'}</span>
              <RangePreviewPlayer
                src={rangeUrl(role)}
                label={role === 'vocals' ? '试听：人声' : '试听：伴奏'}
                startMs={item.start_ms}
                endMs={item.end_ms}
              />
            </label>
          ))}
        </div>
      )}
    </div>
  );
}

function RangePreviewPlayer({ src, label, startMs, endMs }: {
  src: string; label: string; startMs: number; endMs: number;
}) {
  const [offsetMs, setOffsetMs] = useState(0);
  const currentMs = Math.min(endMs, startMs + offsetMs);
  return (
    <div>
      <audio controls preload="none" src={src} aria-label={label} className="w-full"
        onTimeUpdate={(event) => setOffsetMs(Math.round(event.currentTarget.currentTime * 1000))}
        onLoadedMetadata={(event) => setOffsetMs(Math.round(event.currentTarget.currentTime * 1000))} />
      <p className="tabular text-[11px] text-subtle" aria-live="off">
        原曲时间轴：{fmtMs(currentMs)}（{Math.round(currentMs)} ms） / {fmtMs(endMs)}（{endMs} ms）
      </p>
    </div>
  );
}

function StemTile({ asset, outdated }: { asset: AudioAsset; outdated: boolean }) {
  const sync = asset.sync_report as Record<string, any> | null;
  return (
    <div className={cn('rounded-xl border px-4 py-3', outdated ? 'border-warn/50 bg-warn-soft/50' : 'border-line')}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[13px] font-semibold">{ROLE_LABEL[asset.role]}</span>
        <Badge tone="neutral">{asset.source.kind === 'separation' ? '分离' : '导入'}</Badge>
        {outdated ? <Badge tone="warn" dot className="ml-auto">来自更换前的原曲</Badge>
          : sync && <Badge tone={sync.ok ? 'ok' : 'warn'} dot className="ml-auto">{sync.ok ? '同步正常' : '同步未验证'}</Badge>}
      </div>
      {outdated && <div className="mt-1 text-xs text-warn">来自更换前的原曲，需重新分离（点上方“开始分离”）；在此之前不会被使用。</div>}
      <div className="mt-1 text-xs text-muted">
        {fmtMs(asset.duration_ms)} · {asset.sample_rate} Hz · {asset.channels} 声道
        {asset.source.model && <> · {asset.source.model}</>}
      </div>
      {sync && (
        <div className="mt-1.5 text-xs text-subtle">
          偏移 {typeof sync.lag_ms === 'number' ? `${sync.lag_ms.toFixed(1)} ms` : '—'}
          {typeof sync.correlation === 'number' && ` · 相关 ${sync.correlation.toFixed(3)}`}
          {sync.message && <div className="mt-0.5">{sync.message}</div>}
        </div>
      )}
    </div>
  );
}
