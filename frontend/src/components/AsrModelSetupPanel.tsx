import { ChevronDown, ChevronRight, FolderOpen, FolderSearch, Loader2, RefreshCw, Unlink } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { api, readableError } from '@/lib/api';
import { fmtBytes } from '@/lib/format';
import { isLiveJob, pollJobWithRetry } from '@/lib/jobPoll';
import type { AsrDownloadSource, AsrLocalInspectResult, AsrPresetInfo, Job } from '@/lib/types';
import { run, toast } from '@/store/app';
import { Button, Callout, Input, Progress, Segmented, Select } from '@/components/ui';

export interface AsrModelSetupPanelProps {
  preset: AsrPresetInfo;
  disabled?: boolean;
  downloading?: boolean;
  downloadSource: AsrDownloadSource;
  customEndpoint: string;
  onSourceChange: (source: AsrDownloadSource, customEndpoint: string) => void;
  onDownload?: (sourceOverride?: AsrDownloadSource) => void;
  downloadError?: string | null;
  onPresetsChanged: () => Promise<void> | void;
}

const stripPathQuotes = (raw: string): string => {
  let s = (raw || '').trim();
  while (s.length >= 2 && ((s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'")))) {
    s = s.slice(1, -1).trim();
  }
  return s;
};

export function AsrModelSetupPanel({
  preset,
  disabled,
  downloading,
  downloadSource,
  customEndpoint,
  onSourceChange,
  onDownload,
  downloadError,
  onPresetsChanged,
}: AsrModelSetupPanelProps) {
  const [localOpen, setLocalOpen] = useState(false);
  const [localPath, setLocalPath] = useState('');
  const [importMode, setImportMode] = useState<'copy' | 'link'>('copy');
  const [inspecting, setInspecting] = useState(false);
  const [inspectResult, setInspectResult] = useState<AsrLocalInspectResult | null>(null);
  const [importJob, setImportJob] = useState<Job | null>(null);
  const [cancellingId, setCancellingId] = useState<string | null>(null);

  const aliveRef = useRef(true);
  const cancellingRef = useRef<string | null>(null);
  const terminalJobsRef = useRef<Map<string, Job>>(new Map());
  const inspectSeqRef = useRef(0);
  const presetNameRef = useRef(preset.name);
  const localPathRef = useRef(localPath);
  const pollingImportIdRef = useRef<string | null>(null);
  const onPresetsChangedRef = useRef(onPresetsChanged);

  presetNameRef.current = preset.name;
  localPathRef.current = localPath;
  onPresetsChangedRef.current = onPresetsChanged;

  useEffect(() => {
    aliveRef.current = true;
    return () => { aliveRef.current = false; };
  }, []);

  useEffect(() => {
    inspectSeqRef.current += 1;
    setInspecting(false);
    setInspectResult(null);
  }, [preset.name]);

  useEffect(() => {
    if (downloadError) setLocalOpen(true);
  }, [downloadError]);

  const clearCancellingIf = useCallback((jobId: string) => {
    if (cancellingRef.current === jobId) cancellingRef.current = null;
    setCancellingId((id) => (id === jobId ? null : id));
  }, []);

  const updateImportJob = useCallback((j: Job) => {
    if (terminalJobsRef.current.has(j.id) && isLiveJob(j)) return;
    if (!isLiveJob(j)) {
      terminalJobsRef.current.set(j.id, j);
      clearCancellingIf(j.id);
    }
    setImportJob(j);
  }, [clearCancellingIf]);

  const followImportJob = useCallback(async (initial: Job, presetLabel: string) => {
    if (pollingImportIdRef.current === initial.id) return;
    pollingImportIdRef.current = initial.id;
    let cur: Job | null = null;
    try {
      cur = await pollJobWithRetry(initial, {
        aliveRef,
        terminalJobsRef,
        onUpdate: updateImportJob,
        intervalMs: 350,
        maxErrors: 3,
      });
    } catch (err) {
      if (aliveRef.current) setImportJob(null);
      throw err;
    } finally {
      if (pollingImportIdRef.current === initial.id) {
        pollingImportIdRef.current = null;
      }
    }
    if (!cur || !aliveRef.current) return;
    if (cur.status === 'succeeded') {
      const warn = cur.output?.warnings?.[0] as string | undefined;
      toast('ok', '本地模型已就绪', presetLabel);
      if (warn) toast('warn', 'Whisper 模型提示', warn);
      setInspectResult(null);
      setLocalPath('');
      setLocalOpen(false);
      await onPresetsChangedRef.current();
    } else if (cur.status === 'failed') {
      toast('error', '导入本地模型失败', readableError(cur.error || '导入失败'));
    } else if (cur.status === 'cancelled') {
      toast('info', '已取消模型导入');
    }
  }, [updateImportJob]);

  useEffect(() => {
    if (!preset.requires_download) return;
    let cancelled = false;
    void api.get<Job[]>('/api/asr/jobs')
      .then((list) => {
        if (cancelled || !aliveRef.current || !Array.isArray(list)) return;
        const live = list.find(
          (j) => j.kind === 'asr-import' && isLiveJob(j) && j.meta?.preset === preset.name,
        );
        if (live) {
          setLocalOpen(true);
          updateImportJob(live);
          void followImportJob(live, preset.label).catch(() => undefined);
        }
      })
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, [preset.name, preset.label, preset.requires_download, updateImportJob, followImportJob]);

  if (!preset.requires_download) return null;

  const importing = !!importJob && isLiveJob(importJob);
  const busy = !!disabled || !!downloading || importing;
  const targetDir = preset.manual_dir || (preset.models_dir ? `${preset.models_dir}/${preset.name}` : `models/asr/${preset.name}`);
  const canUnlink = !!(preset.linked_path && (preset.source_kind === 'linked' || preset.source_kind === 'linked_missing'));

  const inspectPath = async (rawPath: string) => {
    const cleaned = stripPathQuotes(rawPath);
    const seq = ++inspectSeqRef.current;
    const reqPreset = preset.name;
    if (!cleaned) {
      setInspecting(false);
      setInspectResult({
        valid: false,
        preset: reqPreset,
        detected_preset: null,
        resolved_path: null,
        file_count: 0,
        total_bytes: 0,
        warnings: [],
        error: '请先选择或输入本地模型文件夹路径',
      });
      return;
    }
    setInspecting(true);
    try {
      const res = await api.post<AsrLocalInspectResult>('/api/asr/local/inspect', {
        preset: reqPreset,
        path: cleaned,
      });
      if (
        !aliveRef.current
        || inspectSeqRef.current !== seq
        || presetNameRef.current !== reqPreset
        || stripPathQuotes(localPathRef.current) !== cleaned
      ) {
        return;
      }
      setInspectResult(res);
    } catch (e: any) {
      if (
        !aliveRef.current
        || inspectSeqRef.current !== seq
        || presetNameRef.current !== reqPreset
        || stripPathQuotes(localPathRef.current) !== cleaned
      ) {
        return;
      }
      setInspectResult({
        valid: false,
        preset: reqPreset,
        detected_preset: null,
        resolved_path: null,
        file_count: 0,
        total_bytes: 0,
        warnings: [],
        error: readableError(e?.message ?? e),
      });
    } finally {
      if (aliveRef.current && inspectSeqRef.current === seq) {
        setInspecting(false);
      }
    }
  };

  const pickFolder = () => run(async () => {
    const res = await api.post<{ cancelled: boolean; path: string | null }>('/api/asr/local/pick', {});
    if (!aliveRef.current || res.cancelled || !res.path) return;
    const cleaned = stripPathQuotes(res.path);
    localPathRef.current = cleaned;
    setLocalPath(cleaned);
    await inspectPath(cleaned);
  }, '打开文件夹选择器失败');

  const openModelsDir = () => run(async () => {
    await api.post('/api/asr/local/open-dir', {});
  }, '打开模型目录失败');

  const startImport = () => run(async () => {
    if (!inspectResult?.valid || inspectResult.preset !== preset.name) return;
    const cleaned = stripPathQuotes(localPath);
    if (!cleaned) return;
    cancellingRef.current = null;
    setCancellingId(null);
    const j = await api.post<Job>('/api/asr/local/import', {
      preset: preset.name,
      path: cleaned,
      mode: importMode,
    });
    await followImportJob(j, preset.label);
  }, '导入本地模型失败');

  const cancelImport = async (job: Job) => {
    if (cancellingRef.current === job.id || cancellingId === job.id) return;
    cancellingRef.current = job.id;
    setCancellingId(job.id);
    try {
      const j = await api.post<Job>(`/api/jobs/${job.id}/cancel`, {});
      if (!aliveRef.current) return;
      updateImportJob(j);
    } catch (e: any) {
      if (!aliveRef.current) return;
      try {
        const latest = await api.get<Job>(`/api/jobs/${job.id}`);
        if (!aliveRef.current) return;
        if (!isLiveJob(latest)) {
          updateImportJob(latest);
          return;
        }
      } catch { /* fall through */ }
      clearCancellingIf(job.id);
      toast('error', '取消失败', readableError(e?.message ?? e));
    }
  };

  const unlinkLocal = () => run(async () => {
    await api.post('/api/asr/local/unlink', { preset: preset.name });
    toast('info', '已取消关联本地模型', preset.label);
    await onPresetsChanged();
  }, '取消关联失败');

  return (
    <div className="space-y-2.5">
      {(!preset.downloaded || localOpen) && (
        <div className="grid gap-2 rounded-lg border border-line bg-surface px-3 py-2.5 sm:grid-cols-2">
          <div className="space-y-1">
            <label className="block text-[11px] font-medium text-muted">模型下载源</label>
            <Select
              aria-label="模型下载源"
              value={downloadSource}
              disabled={busy}
              onChange={(e) => onSourceChange(e.target.value as AsrDownloadSource, customEndpoint)}
            >
              <option value="auto">自动选择（并发测速）</option>
              <option value="hf-mirror">HF-Mirror 国内镜像（推荐大陆网络）</option>
              <option value="huggingface">Hugging Face 官方</option>
              <option value="custom">自定义镜像地址</option>
            </Select>
          </div>
          {downloadSource === 'custom' ? (
            <div className="space-y-1">
              <label className="block text-[11px] font-medium text-muted">自定义镜像 URL</label>
              <Input
                aria-label="自定义镜像地址"
                value={customEndpoint}
                disabled={busy}
                placeholder="https://hf-mirror.com"
                onChange={(e) => onSourceChange('custom', e.target.value)}
              />
            </div>
          ) : (
            <div className="flex items-end text-[11px] leading-4 text-subtle">
              {downloadSource === 'auto'
                ? '下载前同时测速官方与国内镜像，谁先响应就用谁；连不上自动切换并快速报错。'
                : downloadSource === 'hf-mirror'
                  ? '固定通过国内镜像 hf-mirror.com 下载，适合直连 Hugging Face 困难时使用。'
                  : '固定从 huggingface.co 官方下载，适合海外网络或已配置稳定代理时使用。'}
            </div>
          )}
        </div>
      )}

      {preset.source_kind === 'linked_missing' && (
        <Callout tone="warn" title="关联的本地模型目录不可用">
          上次关联的路径（<code className="font-mono">{preset.linked_path}</code>）当前不存在、无访问权限或文件不完整，请重新选择目录或取消关联。
        </Callout>
      )}

      {downloadError && (
        <Callout tone="danger" title="模型下载失败">
          <div className="space-y-2">
            <p className="text-xs leading-5">{downloadError}</p>
            <div className="flex flex-wrap gap-2">
              {onDownload && downloadSource !== 'hf-mirror' && (
                <Button size="xs" variant="secondary" disabled={busy} onClick={() => onDownload('hf-mirror')}>
                  改用 HF-Mirror 重试
                </Button>
              )}
              <Button size="xs" variant="ghost" onClick={() => setLocalOpen(true)}>
                导入本地模型…
              </Button>
            </div>
          </div>
        </Callout>
      )}

      <div className="rounded-lg border border-line bg-surface-2/40">
        <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
          <button
            type="button"
            aria-expanded={localOpen}
            onClick={() => setLocalOpen((v) => !v)}
            className="focus-ring flex items-center gap-1.5 text-left text-xs font-medium text-muted hover:text-fg"
          >
            {localOpen ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
            {preset.downloaded ? '管理本地模型（查看目录 / 重新导入）' : '已有本地模型？手动放置或选择本地文件夹导入'}
          </button>
          <div className="flex items-center gap-2">
            {canUnlink && (
              <Button size="xs" variant="ghost" icon={<Unlink className="size-3" />} disabled={busy} onClick={unlinkLocal}>
                取消关联
              </Button>
            )}
            <Button size="xs" variant="ghost" icon={<RefreshCw className="size-3" />} disabled={busy}
              onClick={() => void onPresetsChanged()}>
              刷新检测
            </Button>
          </div>
        </div>

        {localOpen && (
          <div className="space-y-2.5 border-t border-line px-3 py-2.5 text-xs">
            {preset.downloaded && preset.local_path && (
              <div className="rounded-md bg-surface px-2.5 py-1.5 text-[11px] text-muted">
                当前生效路径（{preset.source_kind === 'linked' ? '外部关联' : '本地目录'}）：
                <code className="ml-1 font-mono text-fg break-all">{preset.local_path}</code>
              </div>
            )}

            <div className="space-y-1 text-[11px] leading-5 text-muted">
              <div>
                若从其他电脑或 U 盘拷入完整模型文件夹，可直接复制到以下目录（文件夹内需直接包含{' '}
                <code className="font-mono text-fg">config.json</code> 和权重文件），然后点击“刷新检测”：
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <code className="rounded bg-surface px-2 py-0.5 font-mono text-[11px] text-fg break-all">{targetDir}</code>
                <Button size="xs" variant="soft" icon={<FolderOpen className="size-3.5" />} onClick={openModelsDir}>
                  打开模型文件夹
                </Button>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <Button size="xs" variant="secondary" icon={<FolderSearch className="size-3.5" />}
                disabled={busy || inspecting} onClick={pickFolder}>
                选择本地模型文件夹…
              </Button>
              <Input
                aria-label="本地模型文件夹路径"
                value={localPath}
                disabled={busy || inspecting}
                placeholder="或直接粘贴模型目录绝对路径"
                className="min-w-48 flex-1 text-xs"
                onChange={(e) => {
                  const val = e.target.value;
                  inspectSeqRef.current += 1;
                  localPathRef.current = val;
                  setInspecting(false);
                  setInspectResult(null);
                  setLocalPath(val);
                }}
              />
              <Button size="xs" variant="soft" loading={inspecting} disabled={busy || !stripPathQuotes(localPath)}
                onClick={() => void inspectPath(localPath)}>
                校验目录
              </Button>
            </div>

            {inspectResult && !inspectResult.valid && (
              <Callout tone="danger" title="模型校验未通过">
                {inspectResult.error}
              </Callout>
            )}

            {inspectResult && inspectResult.valid && (
              <div className="space-y-2">
                <Callout tone="ok" title="模型校验通过">
                  <div className="space-y-1 text-[11px]">
                    <div>
                      已识别模型文件：{inspectResult.file_count} 个文件，共 {fmtBytes(inspectResult.total_bytes)}
                    </div>
                    {inspectResult.resolved_path && (
                      <div className="text-muted break-all">目录：{inspectResult.resolved_path}</div>
                    )}
                  </div>
                </Callout>
                {inspectResult.warnings.map((w) => (
                  <Callout key={w} tone="warn">{w}</Callout>
                ))}
                <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
                  <Segmented<'copy' | 'link'>
                    size="sm"
                    label="导入方式"
                    value={importMode}
                    onChange={setImportMode}
                    options={[
                      { value: 'copy', label: '复制到软件目录（推荐）' },
                      { value: 'link', label: '仅关联路径（不复制）' },
                    ]}
                  />
                  <Button size="xs" variant="primary" disabled={busy} onClick={startImport}>
                    确认导入
                  </Button>
                </div>
              </div>
            )}

            {importing && importJob && (
              <div className="flex items-center gap-3 rounded-lg border border-line bg-surface px-3 py-2">
                <Loader2 className="size-4 animate-spin text-accent" />
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="text-xs text-muted">
                    {cancellingId === importJob.id ? '正在取消…' : (importJob.message || '正在导入本地模型…')}
                  </div>
                  <Progress value={importJob.progress} label="导入模型进度" />
                </div>
                <Button size="xs" variant="ghost" disabled={cancellingId === importJob.id}
                  onClick={() => void cancelImport(importJob)}>
                  {cancellingId === importJob.id ? '正在取消…' : '取消'}
                </Button>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
