// Shared audio-grounded pronunciation recognition dialog used in both Detailed Mode
// (ReadingsCard / LineDetail) and Simple Mode (TaskRow post-task re-annotation).

import { ArrowRight, CheckCircle2, ChevronDown, ChevronRight, Download, Headphones, Loader2, Play, Square, Volume2 } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, readableError } from '@/lib/api';
import { cn, fmtMs, toKatakana } from '@/lib/format';
import { isLiveJob, pollJobWithRetry } from '@/lib/jobPoll';
import type {
  AsrDownloadSource, AsrPresetInfo, AudioLineMeta, AudioReadingOutput, AudioSegmentMeta, Job, ProjectView,
} from '@/lib/types';
import { run, toast } from '@/store/app';
import { reexportTask, saveSettings, useSimple } from '@/store/simple';
import { AsrModelSetupPanel } from '@/components/AsrModelSetupPanel';
import {
  Badge, Button, Callout, Dialog, Input, Progress, Segmented, Select,
} from '@/components/ui';

type Scope = 'all' | 'uncertain' | 'issues';

export interface AudioReadingsDialogProps {
  projectId: string;
  title?: string;
  taskId?: string;
  initialLineIds?: string[];
  onClose: () => void;
  onApplied?: (pv: ProjectView) => void;
}

export function AudioReadingsDialog({
  projectId,
  title,
  taskId,
  initialLineIds,
  onClose,
  onApplied,
}: AudioReadingsDialogProps) {
  const settings = useSimple((s) => s.settings);
  const [presets, setPresets] = useState<AsrPresetInfo[]>([]);
  const [preset, setPreset] = useState<string>(settings?.simple.asr_preset ?? 'mms-dict');
  const [device, setDevice] = useState<'auto' | 'cpu'>(settings?.simple.asr_device ?? 'auto');
  const [downloadSource, setDownloadSource] = useState<AsrDownloadSource>(settings?.simple.asr_download_source ?? 'auto');
  const [customEndpoint, setCustomEndpoint] = useState<string>(settings?.simple.asr_custom_endpoint ?? '');
  const [scope, setScope] = useState<Scope>(initialLineIds?.length ? 'all' : 'all');
  const [onlyChanged, setOnlyChanged] = useState(true);
  const [showRejected, setShowRejected] = useState(false);

  const [dlJob, setDlJob] = useState<Job | null>(null);
  const [runJob, setRunJob] = useState<Job | null>(null);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const cancellingRef = useRef<string | null>(null);
  const terminalJobsRef = useRef<Map<string, Job>>(new Map());
  const pollingDlIdRef = useRef<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dlError, setDlError] = useState<string | null>(null);

  const [output, setOutput] = useState<AudioReadingOutput | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [overrides, setOverrides] = useState<Record<string, Record<string, string>>>({});
  const [editingSeg, setEditingSeg] = useState<{ lineId: string; segIndex: number } | null>(null);
  const [editDraft, setEditDraft] = useState('');
  const [applying, setApplying] = useState<'apply' | 'reexport' | null>(null);

  // Audio playback state for auditioning a lyric line directly inside the dialog
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const rafRef = useRef<number>(0);
  const stopAtRef = useRef<number | null>(null);
  const [playingLineId, setPlayingLineId] = useState<string | null>(null);

  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => { aliveRef.current = false; };
  }, []);

  useEffect(() => {
    if (settings?.simple.asr_download_source) setDownloadSource(settings.simple.asr_download_source);
    if (settings?.simple.asr_custom_endpoint !== undefined) setCustomEndpoint(settings.simple.asr_custom_endpoint);
  }, [settings?.simple.asr_download_source, settings?.simple.asr_custom_endpoint]);

  const stopPlayback = useCallback(() => {
    audioRef.current?.pause();
    cancelAnimationFrame(rafRef.current);
    stopAtRef.current = null;
    setPlayingLineId(null);
  }, []);
  useEffect(() => () => stopPlayback(), [stopPlayback]);

  const loadPresets = useCallback(async () => {
    try {
      const list = await api.get<AsrPresetInfo[]>('/api/asr/presets');
      if (aliveRef.current) {
        setPresets(list);
        if (list.length > 0 && !list.some((p) => p.name === preset)) {
          setPreset(list[0].name);
        }
      }
    } catch { /* ignore */ }
  }, [preset]);
  useEffect(() => { void loadPresets(); }, [loadPresets]);

  const selectedPreset = useMemo(
    () => presets.find((p) => p.name === preset) ?? null,
    [presets, preset],
  );
  const needsDownload = !!selectedPreset && selectedPreset.requires_download && !selectedPreset.downloaded;

  const isLive = isLiveJob;

  const clearCancellingIf = useCallback((jobId: string) => {
    if (cancellingRef.current === jobId) cancellingRef.current = null;
    setCancellingId((id) => (id === jobId ? null : id));
  }, []);

  const applyJobUpdate = useCallback((j: Job, setter: (job: Job) => void) => {
    if (terminalJobsRef.current.has(j.id) && isLiveJob(j)) return;
    if (!isLiveJob(j)) {
      terminalJobsRef.current.set(j.id, j);
      clearCancellingIf(j.id);
    }
    setter(j);
  }, [clearCancellingIf]);

  const updateDlJob = useCallback((j: Job) => applyJobUpdate(j, setDlJob), [applyJobUpdate]);
  const updateRunJob = useCallback((j: Job) => applyJobUpdate(j, setRunJob), [applyJobUpdate]);

  const pollJob = useCallback(async (
    initial: Job,
    onUpdate: (j: Job) => void,
    onClear: () => void,
    onDone: (j: Job) => void | Promise<void>,
  ) => {
    let cur: Job | null = null;
    try {
      cur = await pollJobWithRetry(initial, {
        aliveRef,
        terminalJobsRef,
        onUpdate,
        intervalMs: 450,
        maxErrors: 3,
      });
    } catch (err) {
      if (aliveRef.current) onClear();
      throw err;
    }
    if (!cur || !aliveRef.current) return;
    await onDone(cur);
  }, []);

  useEffect(() => {
    if (!selectedPreset?.requires_download) return;
    let cancelled = false;
    void api.get<Job[]>('/api/asr/jobs')
      .then((list) => {
        if (cancelled || !aliveRef.current || !Array.isArray(list)) return;
        const live = list.find(
          (j) => j.kind === 'asr-download' && isLiveJob(j) && j.meta?.preset === preset,
        );
        if (!live || pollingDlIdRef.current === live.id) return;
        pollingDlIdRef.current = live.id;
        void pollJob(live, updateDlJob, () => setDlJob(null), async (done) => {
          if (pollingDlIdRef.current === live.id) pollingDlIdRef.current = null;
          if (done.status === 'succeeded') {
            toast('ok', '语音识别模型已下载', selectedPreset.label ?? preset);
            await loadPresets();
          } else if (done.status === 'failed') {
            setDlError(readableError(done.error || '下载失败'));
          } else if (done.status === 'cancelled') {
            toast('info', '已取消模型下载');
          }
        }).catch((err: any) => {
          if (pollingDlIdRef.current === live.id) pollingDlIdRef.current = null;
          if (aliveRef.current) setDlError(readableError(err?.message ?? '查询下载状态失败'));
        });
      })
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, [preset, selectedPreset?.requires_download, selectedPreset?.label, pollJob, updateDlJob, loadPresets]);

  const cancelActiveJob = async (job: Job, onUpdate: (j: Job) => void) => {
    if (cancellingRef.current === job.id || cancellingId === job.id) return;
    cancellingRef.current = job.id;
    setCancellingId(job.id);
    try {
      const j = await api.post<Job>(`/api/jobs/${job.id}/cancel`, {});
      if (!aliveRef.current) return;
      onUpdate(j);
    } catch (e: any) {
      if (!aliveRef.current) return;
      try {
        const latest = await api.get<Job>(`/api/jobs/${job.id}`);
        if (!aliveRef.current) return;
        if (!isLive(latest)) {
          onUpdate(latest);
          return;
        }
      } catch { /* fall through to original cancel error */ }
      clearCancellingIf(job.id);
      toast('error', '取消失败', readableError(e?.message ?? e));
    }
  };

  const handleSourceChange = (src: AsrDownloadSource, ep: string) => {
    setDownloadSource(src);
    setCustomEndpoint(ep);
    setDlError(null);
    if (src !== 'custom') {
      void saveSettings({ simple: { asr_download_source: src } }).catch(() => undefined);
    }
  };

  const startDownload = (sourceOverride?: AsrDownloadSource) => run(async () => {
    setError(null);
    setDlError(null);
    cancellingRef.current = null;
    setCancellingId(null);
    const effectiveSource = sourceOverride ?? downloadSource;
    if (sourceOverride) setDownloadSource(sourceOverride);
    if (effectiveSource === 'custom' && customEndpoint.trim()) {
      await saveSettings({ simple: { asr_download_source: 'custom', asr_custom_endpoint: customEndpoint.trim() } }).catch(() => undefined);
    }
    const body: Record<string, unknown> = { preset, source: effectiveSource };
    if (effectiveSource === 'custom' && customEndpoint.trim()) {
      body.custom_endpoint = customEndpoint.trim();
    }
    const j = await api.post<Job>('/api/asr/download', body);
    pollingDlIdRef.current = j.id;
    try {
      await pollJob(j, updateDlJob, () => setDlJob(null), async (done) => {
        if (done.status === 'succeeded') {
          toast('ok', '语音识别模型已下载', selectedPreset?.label ?? preset);
          await loadPresets();
        } else if (done.status === 'failed') {
          setDlError(readableError(done.error || '下载失败'));
        } else if (done.status === 'cancelled') {
          toast('info', '已取消模型下载');
        }
      });
    } finally {
      if (pollingDlIdRef.current === j.id) pollingDlIdRef.current = null;
    }
  }, '下载模型失败');

  const startAnalyze = () => run(async () => {
    setError(null);
    stopPlayback();
    cancellingRef.current = null;
    setCancellingId(null);
    const body: Record<string, unknown> = {
      preset,
      device,
      scope,
      use_ctc_verify: true,
    };
    if (initialLineIds?.length) body.line_ids = initialLineIds;
    const j = await api.post<Job>(`/api/projects/${projectId}/readings/audio`, body);
    await pollJob(j, updateRunJob, () => setRunJob(null), (done) => {
      if (done.status === 'succeeded') {
        const res = done.output as AudioReadingOutput | null;
        if (!res?.report) {
          setError('未返回有效听音结果');
          return;
        }
        setOutput(res);
        setOverrides({});
        setEditingSeg(null);
        setShowRejected(false);
        const metaLines = res.audio_meta?.lines ?? {};
        const autoChecked = new Set<string>();
        for (const lr of res.report.lines) {
          if (lr.status !== 'ok') continue;
          const m = metaLines[lr.line_id];
          if (m && m.confidence === 'high' && m.segments.some((s) => s.confidence !== 'rejected')) {
            autoChecked.add(lr.line_id);
          }
        }
        // If nothing was auto-checked as high confidence, select medium changed lines for convenience when single-line
        if (autoChecked.size === 0 && initialLineIds?.length) {
          for (const lr of res.report.lines) {
            if (lr.status === 'ok' && metaLines[lr.line_id]?.segments?.some((s) => s.confidence !== 'rejected')) {
              autoChecked.add(lr.line_id);
            }
          }
        }
        setSelected(autoChecked);
      } else if (done.status === 'failed') {
        setError(readableError(done.error || '听音识别失败'));
      } else if (done.status === 'cancelled') {
        toast('info', '已取消听音识别');
      }
    });
  }, '听音识别失败');

  const playLine = (lineId: string, meta: AudioLineMeta) => {
    if (!output) return;
    if (playingLineId === lineId) {
      stopPlayback();
      return;
    }
    const src = `/api/projects/${projectId}/audio/${output.audio_meta.audio_asset_id}/playback.wav`;
    if (!audioRef.current || audioRef.current.src !== new URL(src, window.location.href).href) {
      audioRef.current = new Audio(src);
    }
    const a = audioRef.current;
    stopPlayback();
    const fromSec = Math.max(0, meta.start_ms - 100) / 1000;
    stopAtRef.current = (meta.end_ms + 150) / 1000;
    setPlayingLineId(lineId);
    try {
      a.currentTime = fromSec;
      void a.play()?.catch?.(() => {});
    } catch { /* ignore in test env */ }
    const tick = () => {
      if (!audioRef.current || stopAtRef.current === null) return;
      if (audioRef.current.currentTime >= stopAtRef.current || audioRef.current.paused) {
        stopPlayback();
        return;
      }
      rafRef.current = requestAnimationFrame(tick);
    };
    rafRef.current = requestAnimationFrame(tick);
  };

  const applySelected = async (andReexport: boolean) => {
    if (!output) return;
    setApplying(andReexport ? 'reexport' : 'apply');
    try {
      const lineIds = [...selected];
      const pv = await api.post<ProjectView & { summary?: { applied?: string[]; conflicts?: string[] } }>(
        `/api/projects/${projectId}/readings/audio/apply`,
        {
          report_id: output.report_id,
          line_ids: lineIds,
          segment_overrides: Object.keys(overrides).length ? overrides : undefined,
        },
      );
      onApplied?.(pv);
      const count = pv.summary?.applied?.length ?? lineIds.length;
      const conflictCount = pv.summary?.conflicts?.length ?? 0;
      if (conflictCount) {
        toast('error', `${conflictCount} 行与听音预览冲突`, '这些行已被修改或跳过，未覆盖；请重新听音识别');
      }
      if (andReexport && taskId && count > 0) {
        await reexportTask(taskId, count);
        toast('ok', `已应用 ${count} 行读音`, '任务已重新加入队列，将自动对齐并导出视频');
      } else if (!conflictCount || count > 0) {
        toast('ok', '听音读音已应用', `已更新 ${count} 行`);
      }
      onClose();
    } catch (e: any) {
      toast('error', '应用失败', readableError(e?.message ?? e));
    } finally {
      if (aliveRef.current) setApplying(null);
    }
  };

  const downloading = !!dlJob && (dlJob.status === 'queued' || dlJob.status === 'running');
  const running = !!runJob && (runJob.status === 'queued' || runJob.status === 'running');

  const { displayLines, acceptedLineCount, rejectedOnlyLines, rejectedSegCount, rejectedLineCount } = useMemo(() => {
    if (!output) {
      return {
        displayLines: [] as AudioReadingOutput['report']['lines'],
        acceptedLineCount: 0,
        rejectedOnlyLines: [] as AudioReadingOutput['report']['lines'],
        rejectedSegCount: 0,
        rejectedLineCount: 0,
      };
    }
    const metaLines = output.audio_meta?.lines ?? {};
    const isRejectedUnoverridden = (lineId: string, sm: AudioSegmentMeta) =>
      sm.confidence === 'rejected' && !(overrides[lineId]?.[String(sm.seg_index)]);
    const hasAcceptedChange = (lineId: string) => {
      const m = metaLines[lineId];
      const lineOv = overrides[lineId];
      return (m?.segments?.some((sm) => sm.confidence !== 'rejected') ?? false)
        || (lineOv ? Object.keys(lineOv).length > 0 : false);
    };

    let acceptedCount = 0;
    let rejSegs = 0;
    let rejLines = 0;
    const rejOnly: AudioReadingOutput['report']['lines'] = [];

    for (const lr of output.report.lines) {
      const m = metaLines[lr.line_id];
      const accepted = hasAcceptedChange(lr.line_id);
      if (accepted) acceptedCount += 1;
      const lineRejCount = m?.segments?.filter((sm) => isRejectedUnoverridden(lr.line_id, sm)).length ?? 0;
      if (lineRejCount > 0) {
        rejSegs += lineRejCount;
        rejLines += 1;
        if (!accepted) rejOnly.push(lr);
      }
    }

    const visible = onlyChanged
      ? output.report.lines.filter((lr) => hasAcceptedChange(lr.line_id))
      : output.report.lines;

    return {
      displayLines: visible,
      acceptedLineCount: acceptedCount,
      rejectedOnlyLines: rejOnly,
      rejectedSegCount: rejSegs,
      rejectedLineCount: rejLines,
    };
  }, [output, onlyChanged, overrides]);

  const toggleLine = (id: string) => {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setSelected(next);
  };

  const commitOverride = (lineId: string, segIndex: number, val: string) => {
    const trimmed = val.trim();
    if (!trimmed) {
      setEditingSeg(null);
      return;
    }
    setOverrides((prev) => ({
      ...prev,
      [lineId]: { ...(prev[lineId] ?? {}), [String(segIndex)]: trimmed },
    }));
    setSelected((prev) => {
      const n = new Set(prev);
      n.add(lineId);
      return n;
    });
    setEditingSeg(null);
  };

  return (
    <Dialog
      open
      wide
      onOpenChange={(o) => { if (!o && !applying) onClose(); }}
      title={<span className="flex items-center gap-2"><Headphones className="size-4 text-accent" />听音自动标注读音{title ? ` · ${title}` : ''}</span>}
      description="先由内置歌声模型直接对词典多音字候选声学优选（避免常规词误报），再用所选模型补抓词典外的当て字与特殊唱法。不会覆盖已人工确认锁定的读音。"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={!!applying}>关闭</Button>
          {output && (
            taskId ? (
              <>
                <Button variant="secondary" loading={applying === 'apply'} disabled={!!applying || selected.size === 0}
                  onClick={() => void applySelected(false)}>
                  仅更新读音（{selected.size} 行）
                </Button>
                <Button variant="primary" loading={applying === 'reexport'} disabled={!!applying || selected.size === 0}
                  onClick={() => void applySelected(true)}>
                  应用并重新生成视频（{selected.size} 行）
                </Button>
              </>
            ) : (
              <Button variant="primary" loading={applying === 'apply'} disabled={!!applying || selected.size === 0}
                onClick={() => void applySelected(false)}>
                应用所选 {selected.size} 行
              </Button>
            )
          )}
        </>
      }
    >
      <div className="space-y-4">
        <div className="grid gap-3 rounded-xl border border-line bg-surface-2/50 p-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-xs font-medium text-muted">
              <span>语音识别模型</span>
              {selectedPreset && (
                <Badge tone={selectedPreset.downloaded ? 'ok' : 'warn'}>
                  {selectedPreset.requires_download
                    ? (selectedPreset.downloaded ? '已离线就绪' : '未下载')
                    : '内置免下载'}
                </Badge>
              )}
            </div>
            <Select aria-label="语音识别模型" value={preset} disabled={downloading || running}
              onChange={(e) => setPreset(e.target.value)}>
              {presets.length === 0 ? (
                <option value={preset}>{preset}</option>
              ) : presets.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.label}（{p.size_hint}）
                </option>
              ))}
            </Select>
            {selectedPreset && <p className="text-[11px] leading-4 text-subtle">{selectedPreset.notes}</p>}
          </div>

          <div className="flex flex-col justify-between gap-2">
            {!initialLineIds?.length && (
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-medium text-muted">识别范围</span>
                <Segmented<Scope> size="sm" label="识别范围" value={scope} onChange={setScope}
                  options={[
                    { value: 'all', label: '全部行' },
                    { value: 'uncertain', label: '仅待确认' },
                    { value: 'issues', label: '仅异常行' },
                  ]} />
              </div>
            )}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-medium text-muted">推理设备</span>
              <Segmented<'auto' | 'cpu'> size="sm" label="推理设备" value={device} onChange={setDevice}
                options={[{ value: 'auto', label: '自动（GPU / MPS）' }, { value: 'cpu', label: '仅 CPU' }]} />
            </div>
            <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
              {needsDownload && (
                <Button size="sm" variant="soft" icon={<Download className="size-4" />}
                  loading={downloading} disabled={running} onClick={() => void startDownload()}>
                  下载模型
                </Button>
              )}
              <Button size="sm" variant="primary" icon={<Headphones className="size-4" />}
                loading={running} disabled={downloading || needsDownload}
                disabledReason={needsDownload ? '请先下载所选本地模型' : undefined}
                onClick={startAnalyze}>
                {output ? '重新听音识别' : '开始听音识别'}
              </Button>
            </div>
          </div>
        </div>

        {selectedPreset && selectedPreset.requires_download && (
          <AsrModelSetupPanel
            preset={selectedPreset}
            disabled={running}
            downloading={downloading}
            downloadSource={downloadSource}
            customEndpoint={customEndpoint}
            onSourceChange={handleSourceChange}
            onDownload={(src) => void startDownload(src)}
            downloadError={dlError}
            onPresetsChanged={loadPresets}
          />
        )}

        {downloading && dlJob && (
          <div className="flex items-center gap-3 rounded-lg border border-line px-3 py-2">
            <Loader2 className="size-4 animate-spin text-accent" />
            <div className="min-w-0 flex-1 space-y-1">
              <div className="text-xs text-muted">
                {cancellingId === dlJob.id ? '正在取消…' : (dlJob.message || '正在下载模型…')}
              </div>
              <Progress value={dlJob.progress} label="模型下载进度" />
            </div>
            <Button size="xs" variant="ghost" disabled={cancellingId === dlJob.id}
              onClick={() => void cancelActiveJob(dlJob, updateDlJob)}>
              {cancellingId === dlJob.id ? '正在取消…' : '取消'}
            </Button>
          </div>
        )}

        {running && runJob && (
          <div className="flex items-center gap-3 rounded-lg border border-line px-3 py-2">
            <Loader2 className="size-4 animate-spin text-accent" />
            <div className="min-w-0 flex-1 space-y-1">
              <div className="text-xs text-muted">
                {cancellingId === runJob.id ? '正在取消…' : (runJob.message || '正在听音识别…')}
              </div>
              <Progress value={runJob.progress} label="听音识别进度" />
            </div>
            <Button size="xs" variant="ghost" disabled={cancellingId === runJob.id}
              onClick={() => void cancelActiveJob(runJob, updateRunJob)}>
              {cancellingId === runJob.id ? '正在取消…' : '取消'}
            </Button>
          </div>
        )}

        {error && <Callout tone="danger" title="未能完成">{error}</Callout>}

        {output && (
          <div className="space-y-3">
            {output.audio_meta.warnings.map((w) => <Callout key={w} tone="warn">{w}</Callout>)}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <Badge tone="neutral">音轨：{output.audio_meta.audio_role === 'vocals' ? '人声分轨' : '原曲'}</Badge>
                <Badge tone="neutral">用时 {output.audio_meta.elapsed_s} 秒</Badge>
                <Badge tone="accent">已选 {selected.size} 行</Badge>
              </div>
              <Segmented<'changed' | 'all'> size="sm" label="显示行" value={onlyChanged ? 'changed' : 'all'}
                onChange={(v) => setOnlyChanged(v === 'changed')}
                options={[{ value: 'changed', label: `仅显示通过项（${acceptedLineCount}）` }, { value: 'all', label: `全部 ${output.report.lines.length} 行` }]} />
            </div>

            {displayLines.length === 0 ? (
              rejectedSegCount > 0 ? (
                <Callout tone="ok" title="没有通过声学验证的读音改动">
                  现有读音已与歌声一致；另有 {rejectedSegCount} 处声学未通过的识别项已默认隐藏，如需核对可在下方展开查看。
                </Callout>
              ) : (
                <Callout tone="ok" title="没有发现需要修改的读音">
                  现有读音与歌声发音一致，或可切换为“全部行”查看识别到的逐句假名。
                </Callout>
              )
            ) : (
              <div className="overflow-hidden rounded-xl border border-line">
                <div className="flex items-center gap-3 border-b border-line bg-surface-2 px-3 py-2 text-xs text-muted">
                  <input type="checkbox" className="size-4 accent-[var(--c-accent)]"
                    checked={displayLines.length > 0 && displayLines.every((l) => selected.has(l.line_id))}
                    onChange={(e) => setSelected(new Set(e.target.checked ? displayLines.filter((l) => l.status === 'ok').map((l) => l.line_id) : []))} />
                  <span>勾选要应用的歌词行（点击变化词条可手动微调）</span>
                </div>
                <ul className="max-h-[380px] divide-y divide-line overflow-y-auto">
                  {displayLines.map((lr) => {
                    const meta = output.audio_meta.lines[lr.line_id];
                    const lineOverrides = overrides[lr.line_id] ?? {};
                    const visibleSegments = meta
                      ? meta.segments.filter((sm) => sm.confidence !== 'rejected' || !!lineOverrides[String(sm.seg_index)] || showRejected)
                      : [];
                    return (
                      <AudioLineRow
                        key={lr.line_id}
                        lr={lr}
                        meta={meta}
                        segments={visibleSegments}
                        checked={selected.has(lr.line_id)}
                        canSelect={lr.status === 'ok'}
                        onToggle={() => toggleLine(lr.line_id)}
                        isPlaying={playingLineId === lr.line_id}
                        onPlay={() => meta && playLine(lr.line_id, meta)}
                        lineOverrides={lineOverrides}
                        editingSeg={editingSeg}
                        editDraft={editDraft}
                        onDraftChange={setEditDraft}
                        onStartEdit={(sm) => {
                          setEditingSeg({ lineId: lr.line_id, segIndex: sm.seg_index });
                          setEditDraft(lineOverrides[String(sm.seg_index)] ?? sm.new_reading);
                        }}
                        onCommit={(segIndex, v) => commitOverride(lr.line_id, segIndex, v)}
                        onCancelEdit={() => setEditingSeg(null)}
                      />
                    );
                  })}
                </ul>
              </div>
            )}

            {rejectedSegCount > 0 && (
              <div className="rounded-xl border border-line bg-surface-2/40">
                <button
                  type="button"
                  aria-expanded={showRejected}
                  onClick={() => setShowRejected((v) => !v)}
                  className="focus-ring flex w-full items-center justify-between gap-2 rounded-xl px-3 py-2 text-left text-xs text-muted hover:bg-surface-2"
                >
                  <span className="flex items-center gap-1.5 font-medium">
                    {showRejected ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
                    {showRejected
                      ? `收起声学未通过的识别项（${rejectedSegCount} 处 · ${rejectedLineCount} 行）`
                      : `查看声学未通过的识别项（${rejectedSegCount} 处 · ${rejectedLineCount} 行，默认隐藏）`}
                  </span>
                  <span className="text-[11px] text-subtle">低置信误报已过滤</span>
                </button>
                {showRejected && (
                  onlyChanged && rejectedOnlyLines.length > 0 ? (
                    <ul className="max-h-[260px] divide-y divide-line overflow-y-auto border-t border-line">
                      {rejectedOnlyLines.map((lr) => {
                        const meta = output.audio_meta.lines[lr.line_id];
                        const lineOverrides = overrides[lr.line_id] ?? {};
                        const rejSegments = meta
                          ? meta.segments.filter((sm) => sm.confidence === 'rejected' && !lineOverrides[String(sm.seg_index)])
                          : [];
                        return (
                          <AudioLineRow
                            key={lr.line_id}
                            lr={lr}
                            meta={meta}
                            segments={rejSegments}
                            isPlaying={playingLineId === lr.line_id}
                            onPlay={() => meta && playLine(lr.line_id, meta)}
                            lineOverrides={lineOverrides}
                            editingSeg={editingSeg}
                            editDraft={editDraft}
                            onDraftChange={setEditDraft}
                            onStartEdit={(sm) => {
                              setEditingSeg({ lineId: lr.line_id, segIndex: sm.seg_index });
                              setEditDraft(lineOverrides[String(sm.seg_index)] ?? sm.new_reading);
                            }}
                            onCommit={(segIndex, v) => commitOverride(lr.line_id, segIndex, v)}
                            onCancelEdit={() => setEditingSeg(null)}
                          />
                        );
                      })}
                    </ul>
                  ) : (
                    <div className="border-t border-line px-3 py-2 text-[11px] text-muted">
                      已在上方的歌词列表中展开显示所有声学未通过的词条（标灰显示，默认不会应用；点击词条仍可手动微调）。
                    </div>
                  )
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </Dialog>
  );
}

function AudioLineRow({
  lr,
  meta,
  segments,
  checked,
  canSelect,
  onToggle,
  isPlaying,
  onPlay,
  lineOverrides,
  editingSeg,
  editDraft,
  onDraftChange,
  onStartEdit,
  onCommit,
  onCancelEdit,
}: {
  lr: AudioReadingOutput['report']['lines'][number];
  meta?: AudioLineMeta;
  segments: AudioSegmentMeta[];
  checked?: boolean;
  canSelect?: boolean;
  onToggle?: () => void;
  isPlaying: boolean;
  onPlay: () => void;
  lineOverrides: Record<string, string>;
  editingSeg: { lineId: string; segIndex: number } | null;
  editDraft: string;
  onDraftChange: (v: string) => void;
  onStartEdit: (sm: AudioSegmentMeta) => void;
  onCommit: (segIndex: number, v: string) => void;
  onCancelEdit: () => void;
}) {
  const selectable = onToggle !== undefined;
  return (
    <li className={cn('px-3 py-2.5', selectable && !canSelect && 'bg-surface-2/40')}>
      <div className="flex items-start gap-2.5">
        {selectable && (
          <input
            type="checkbox"
            className="mt-1 size-4 accent-[var(--c-accent)]"
            disabled={!canSelect}
            checked={!!checked}
            onChange={onToggle}
          />
        )}
        <div className="min-w-0 flex-1 space-y-1.5">
          <div className="flex flex-wrap items-center gap-2">
            {meta && (
              <Button
                size="xs"
                variant={isPlaying ? 'primary' : 'soft'}
                icon={isPlaying ? <Square className="size-3 fill-current" /> : <Play className="size-3 fill-current" />}
                onClick={onPlay}
              >
                {isPlaying ? '停止' : fmtMs(meta.start_ms)}
              </Button>
            )}
            <span className="text-[13px] font-medium">
              {lr.diff.map((d) => d.surface).join('') || lr.line_id}
            </span>
            {selectable && meta?.confidence === 'high' && (
              <Badge tone="ok"><CheckCircle2 className="mr-0.5 inline size-3" />高置信 · 声学验证</Badge>
            )}
            {selectable && meta?.confidence === 'medium' && (
              <Badge tone="warn"><Volume2 className="mr-0.5 inline size-3" />建议试听</Badge>
            )}
          </div>

          {meta && (
            <div className="text-[11px] text-muted">
              {meta.heard_kana ? (
                <>听到发音：<span className="font-mono text-fg">{meta.heard_kana}</span></>
              ) : meta.segments.some((s) => s.match_kind === 'mms_dict') ? (
                <span>已由内置歌声模型完成词典多候选声学优选</span>
              ) : (
                <>听到发音：<span className="font-mono text-fg">（未识别出清晰假名）</span></>
              )}
            </div>
          )}

          {segments.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {segments.map((sm) => (
                <AudioSegChip
                  key={sm.seg_index}
                  sm={sm}
                  override={lineOverrides[String(sm.seg_index)]}
                  editing={editingSeg?.lineId === lr.line_id && editingSeg.segIndex === sm.seg_index}
                  editDraft={editDraft}
                  onDraftChange={onDraftChange}
                  onStartEdit={() => onStartEdit(sm)}
                  onCommit={(v) => onCommit(sm.seg_index, v)}
                  onCancelEdit={onCancelEdit}
                />
              ))}
            </div>
          )}
        </div>
      </div>
    </li>
  );
}

function AudioSegChip({
  sm,
  override,
  editing,
  editDraft,
  onDraftChange,
  onStartEdit,
  onCommit,
  onCancelEdit,
}: {
  sm: AudioSegmentMeta;
  override?: string;
  editing: boolean;
  editDraft: string;
  onDraftChange: (v: string) => void;
  onStartEdit: () => void;
  onCommit: (v: string) => void;
  onCancelEdit: () => void;
}) {
  if (editing) {
    return (
      <span className="inline-flex items-center gap-1 rounded-lg border border-accent bg-surface px-1.5 py-0.5 text-xs">
        <span className="font-medium">{sm.surface}</span>
        <Input
          autoFocus
          value={editDraft}
          onChange={(e) => onDraftChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') onCommit(editDraft);
            else if (e.key === 'Escape') onCancelEdit();
          }}
          onBlur={() => onCommit(editDraft)}
          className="h-6 w-24 px-1.5 text-xs"
          aria-label={`修改 ${sm.surface} 的读音`}
        />
      </span>
    );
  }
  const shownNew = override ?? (sm.katakana ? toKatakana(sm.new_reading) : sm.new_reading);
  const deltaText = sm.delta_score != null ? ` (${sm.delta_score >= 0 ? '+' : ''}${sm.delta_score.toFixed(2)})` : '';
  return (
    <button
      type="button"
      onClick={onStartEdit}
      title="点击可微调这个词的读音"
      className={cn(
        'focus-ring inline-flex items-center gap-1.5 rounded-lg border px-2 py-1 text-xs transition hover:border-accent',
        sm.confidence === 'rejected'
          ? 'border-line bg-surface-2 text-subtle opacity-75'
          : sm.confidence === 'high'
            ? 'border-ok/40 bg-ok-soft/70 text-fg'
            : 'border-warn/40 bg-warn-soft/70 text-fg',
      )}
    >
      <span className="font-medium">{sm.surface}</span>
      <span className="text-subtle line-through">{sm.old_reading || '—'}</span>
      <ArrowRight className="size-3 text-accent" />
      <span className="font-semibold text-accent">{shownNew}</span>
      {deltaText && <span className="text-[10px] text-muted">{deltaText}</span>}
      {override && <Badge tone="info">已微调</Badge>}
      {!override && sm.confidence !== 'rejected' && sm.match_kind === 'mms_dict' && (
        <Badge tone="neutral">词典优选</Badge>
      )}
      {sm.confidence === 'rejected' && <Badge tone="neutral">声学未通过</Badge>}
    </button>
  );
}
