// 设置页：极简模式的一键流程用到的全部选项。每项修改立即保存到本机。

import { ArrowUpCircle, Bot, Crosshair, Download, Film, HardDrive, Headphones, Loader2, Scissors, Subtitles } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { api, readableError } from '@/lib/api';
import { isLiveJob, pollJobWithRetry } from '@/lib/jobPoll';
import type { AppSettings, AsrDownloadSource, AsrPresetInfo, FontFamily, Job, KaraokeStyle, StorageInfo } from '@/lib/types';
import { AsrModelSetupPanel } from '@/components/AsrModelSetupPanel';
import { cn, fmtBytes } from '@/lib/format';
import { loadProjects, run, toast, useApp } from '@/store/app';
import { loadSettings, saveSettings, useSimple } from '@/store/simple';
import { loadUpdate, useUpdate } from '@/store/update';
import { updateHowTo } from '@/components/shell/UpdateBadge';
import { AiSettingsForm } from '@/components/AiSettingsForm';
import { DiagnosticsButton } from '@/components/DiagnosticsButton';
import { DirInput } from '@/components/DirInput';
import { loadStorage, StorageDialog } from '@/components/StorageDialog';
import { StylePanel } from '@/components/karaoke/StylePanel';
import { arrowNav, Badge, Button, Callout, Card, CardBody, CardHeader, Field, Progress, Segmented, Select, Spinner, Switch } from '@/components/ui';
import { HelpButton, resetTips } from '@/components/guide/Help';

type Simple = AppSettings['simple'];

/** 导出目录: a path box with a browse button; saved on blur and right after picking a folder. */
function ExportDirInput({ value, onSave }: { value: string; onSave: (v: string) => void }) {
  const [v, setV] = useState(value);
  const commit = (next: string) => {
    const t = next.trim();
    if (t !== value) onSave(t);
  };
  return (
    <DirInput value={v} onChange={setV} onBlur={() => commit(v)}
      onPicked={(p) => commit(p)}
      placeholder="例如 C:\Users\me\Documents\My Workspace\karaoke\Video" ariaLabel="导出目录" />
  );
}

// one category at a time (a menu on the left, tabs on a narrow screen): the page is never one long list
const TABS = [
  { id: 'ai', label: 'AI 注音', icon: <Bot className="size-4" /> },
  { id: 'separation', label: '人声分离', icon: <Scissors className="size-4" /> },
  { id: 'calibration', label: '开头对齐', icon: <Crosshair className="size-4" /> },
  { id: 'style', label: '字幕样式', icon: <Subtitles className="size-4" /> },
  { id: 'output', label: '输出视频', icon: <Film className="size-4" /> },
  { id: 'storage', label: '存储空间', icon: <HardDrive className="size-4" /> },
  { id: 'about', label: '更新与反馈', icon: <ArrowUpCircle className="size-4" /> },
] as const;
type Tab = (typeof TABS)[number]['id'];
const TAB_KEY = 'kara.settings.tab';

function storedTab(): Tab {
  try {
    const v = localStorage.getItem(TAB_KEY);
    if (TABS.some((t) => t.id === v)) return v as Tab;
  } catch { /* ignore */ }
  return 'ai';
}

function SettingsNav({ value, onChange }: { value: Tab; onChange: (t: Tab) => void }) {
  return (
    <nav role="tablist" aria-label="设置分类" aria-orientation="vertical" onKeyDown={(e) => arrowNav(e, 'tab')}
      className="-mx-4 flex gap-1 overflow-x-auto px-4 pb-1 md:sticky md:top-0 md:mx-0 md:flex-col md:overflow-visible md:px-0 md:pb-0">
      {TABS.map((t) => (
        <button key={t.id} type="button" role="tab" aria-selected={value === t.id} tabIndex={value === t.id ? 0 : -1}
          onClick={() => onChange(t.id)}
          className={cn('focus-ring flex shrink-0 items-center gap-2 rounded-lg px-3 py-2 text-left text-[13px] font-medium whitespace-nowrap transition',
            value === t.id ? 'bg-accent-soft text-accent' : 'text-muted hover:bg-surface-2 hover:text-fg')}>
          {t.icon}{t.label}
        </button>
      ))}
    </nav>
  );
}

export function SimpleSettings() {
  const settings = useSimple((s) => s.settings);
  const settingsError = useSimple((s) => s.settingsError);
  const info = useApp((s) => s.info);
  const [retrying, setRetrying] = useState(false);
  const [tab, setTabState] = useState<Tab>(storedTab);
  const root = useRef<HTMLDivElement>(null);
  const setTab = (t: Tab) => {
    if (t === tab) return;
    setTabState(t);
    try { localStorage.setItem(TAB_KEY, t); } catch { /* ignore */ }
    // the menu stays in view while the page scrolls: another category starts at the top of the page
    const main = root.current?.closest('main');
    if (main) main.scrollTop = 0;
  };
  const header = (
    <div>
      <h1 className="text-2xl font-semibold tracking-tight">设置</h1>
      <p className="mt-1 text-sm text-muted">“开始制作”会按这里的选项自动完成每一步。修改立即保存，只对之后添加的任务生效（已在队列里的任务按添加时的选项完成）。</p>
    </div>
  );
  if (!settings) {
    const retry = async () => {
      setRetrying(true);
      try { await run(() => loadSettings(), '读取设置失败'); } finally { setRetrying(false); }
    };
    return (
      <div className="space-y-6">
        {header}
        {settingsError ? (
          <Callout tone="danger" title="读取设置失败" actions={<Button size="sm" loading={retrying} onClick={() => void retry()}>重试</Button>}>
            {settingsError}
          </Callout>
        ) : (
          <div className="flex items-center gap-2 text-sm text-muted" role="status"><Spinner />正在读取设置…</div>
        )}
      </div>
    );
  }
  const s = settings.simple;
  const save = (patch: Partial<Simple>) => run(() => saveSettings({ simple: patch }), '保存设置失败');

  return (
    <div ref={root} className="space-y-6">
      {header}

      <div className="grid items-start gap-6 md:grid-cols-[168px_minmax(0,1fr)]">
        <SettingsNav value={tab} onChange={setTab} />
        <div className="min-w-0 space-y-6">
          {tab === 'ai' && (
            <div className="space-y-6">
              <Card>
                <CardHeader icon={<Bot className="size-4" />} title="AI 注音" help={<HelpButton k="settings.ai" />} description="用 AI 检查每个字的读音（例如「今君」读 いま きみ，「真新」读 まっさら）。读音越准，对齐越准。" />
                <CardBody className="space-y-4">
                  <AiSettingsForm />
                </CardBody>
              </Card>
              <AsrSettingsCard s={s} onSave={save} />
            </div>
          )}
          {tab === 'separation' && (
            <Card>
              <CardHeader icon={<Scissors className="size-4" />} title="人声分离" help={<HelpButton k="settings.separation" />} description="先把人声和伴奏分开：对齐更准，也能生成降低人声的伴唱视频。最耗时的一步（GPU / Apple 芯片约 1–3 分钟）。" />
              <CardBody className="space-y-4">
                {info && !info.separation_available && (
                  <Callout tone="warn" title="未安装分离组件">会跳过这一步，使用原曲对齐。安装后重启服务：<code className="font-mono text-xs">uv pip install -e ".[separation]"</code></Callout>
                )}
                <Switch checked={s.separate} onChange={(v) => save({ separate: v })} label="分离人声" />
                {s.separate && (
                  <>
                    <div className="grid gap-4 sm:grid-cols-2">
                      <Field label="模型">
                        <Select value={s.separation_preset} disabled={!info} onChange={(e) => save({ separation_preset: e.target.value })}>
                          {/* the saved choice is always listed, also while the list loads or when it is no longer offered */}
                          {!info?.separation_presets.some((p) => p.name === s.separation_preset) && (
                            <option value={s.separation_preset}>{s.separation_preset}{info ? '（不可用）' : '（读取模型列表中…）'}</option>
                          )}
                          {(info?.separation_presets ?? []).map((p) => <option key={p.name} value={p.name}>{p.name}（{p.architecture}）</option>)}
                        </Select>
                      </Field>
                      <Group label="运行设备">
                        <Segmented<'auto' | 'cpu'> label="运行设备" value={s.separation_device} onChange={(v) => save({ separation_device: v })}
                          options={[{ value: 'auto', label: '自动（GPU / MPS）' }, { value: 'cpu', label: '仅 CPU' }]} />
                      </Group>
                    </div>
                    <div className="overflow-hidden rounded-lg border border-line text-xs">
                      <table className="w-full text-left">
                        <thead>
                          <tr className="bg-surface-2 text-fg">
                            <th className="px-3 py-1.5 font-medium">模型</th>
                            <th className="px-3 py-1.5 font-medium">什么时候用</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-line text-muted">
                          <tr>
                            <td className="px-3 py-1.5 font-medium whitespace-nowrap text-fg">karaoke-roformer</td>
                            <td className="px-3 py-1.5">默认：卡拉OK伴唱，只消主唱，和声留在伴奏里；有二胡、萨克斯等像人声的器乐时也不容易误伤</td>
                          </tr>
                          <tr>
                            <td className="px-3 py-1.5 font-medium whitespace-nowrap text-fg">melband-roformer</td>
                            <td className="px-3 py-1.5">要提取全部人声（含和声）时用；分离干净，速度与质量平衡</td>
                          </tr>
                          <tr>
                            <td className="px-3 py-1.5 font-medium whitespace-nowrap text-fg">bs-roformer</td>
                            <td className="px-3 py-1.5">极限人声提取质量，耗时约为 melband 的 1.5–2 倍</td>
                          </tr>
                          <tr>
                            <td className="px-3 py-1.5 font-medium whitespace-nowrap text-fg">mdx-fast</td>
                            <td className="px-3 py-1.5">最快，质量较低，适合快速试听</td>
                          </tr>
                          <tr>
                            <td className="px-3 py-1.5 font-medium whitespace-nowrap text-fg">demucs-htdemucs</td>
                            <td className="px-3 py-1.5">四分轨模型：鼓、贝斯、其他合并为伴奏</td>
                          </tr>
                          <tr>
                            <td className="px-3 py-1.5 font-medium whitespace-nowrap text-fg">mdx23c-instvoc</td>
                            <td className="px-3 py-1.5">高频时间分辨率好：女高音、演歌 / 岛呗式高音区、大颤音的残留明显更少</td>
                          </tr>
                          <tr>
                            <td className="px-3 py-1.5 font-medium whitespace-nowrap text-fg">kim-vocal-2</td>
                            <td className="px-3 py-1.5">高音域人声干净；注意会把和声也一并剥掉</td>
                          </tr>
                          <tr>
                            <td className="px-3 py-1.5 font-medium whitespace-nowrap text-fg">instvoc-duality-v2</td>
                            <td className="px-3 py-1.5">训练集偏日系 / anisong，日式高音女声更稳</td>
                          </tr>
                          <tr>
                            <td className="px-3 py-1.5 font-medium whitespace-nowrap text-fg">melband-roformer-hi</td>
                            <td className="px-3 py-1.5">高音增强：先降 3 个半音分离再还原，再用 MDX23C 二次清理残留高音；耗时约为 3 倍，清理会把和声也剥掉</td>
                          </tr>
                          <tr>
                            <td className="px-3 py-1.5 font-medium whitespace-nowrap text-fg">karaoke-roformer-hi</td>
                            <td className="px-3 py-1.5">保留和声 + 高音增强：降 3 个半音分离再还原，不做二次清理（和声不会被误剥）</td>
                          </tr>
                        </tbody>
                      </table>
                    </div>
                  </>
                )}
              </CardBody>
            </Card>
          )}
          {tab === 'calibration' && (
            <Card>
              <CardHeader icon={<Crosshair className="size-4" />} title="歌词开头对齐" help={<HelpButton k="settings.calibration" />} description="视频的声音经常和 LRC 歌词里的时间差一段（片头、不同版本）。每个 LRC 任务需要先找出这段偏移。" />
              <CardBody className="space-y-3">
                <Group label="偏移怎么确定">
                  <Segmented<Simple['calibration']> label="偏移怎么确定" value={s.calibration} onChange={(v) => save({ calibration: v })}
                    options={[{ value: 'manual', label: '手动标记第一句' }, { value: 'auto', label: '自动检测' }]} />
                </Group>
                <p className="text-xs text-muted">
                  {s.calibration === 'manual'
                    ? '添加任务后马上请你在波形上标出第一句开始唱的位置，最准。'
                    : '人声分离后先试对齐整首歌，用大多数歌词行一致的偏移，不需要原曲音频。没把握时（行数太少、只有部分行对得上、视频是别的速度或剪辑过）仍会请你确认，标记会放在检测到的位置。'}
                </p>
                {s.calibration === 'auto' && !s.separate && (
                  <Callout tone="warn">没有分离人声时，自动检测在原曲上进行，伴奏会让它更容易没把握。</Callout>
                )}
              </CardBody>
            </Card>
          )}
          {tab === 'style' && (
            <DefaultStyleCard style={s.karaoke} />
          )}
          {tab === 'output' && (
            <Card>
              <CardHeader icon={<Film className="size-4" />} title="输出视频" help={<HelpButton k="settings.output" />} description="任务完成后自动把字幕烧录进视频（没有视频时生成纯黑背景的视频）。" />
              <CardBody className="space-y-4">
                <Switch checked={s.auto_export} onChange={(v) => save({ auto_export: v })} label="完成后自动生成视频" />
                {s.auto_export && (
                  <>
                    <p className="text-xs text-muted">视频里的声音（原声 / 降低人声 / 无声）每首歌在“制作”页第 4 步选择，并会记住上次的选择。</p>
                    <Group label="画质">
                      <Segmented<Simple['quality']> label="画质" value={s.quality} onChange={(v) => save({ quality: v })}
                        options={[{ value: 'standard', label: '标准（较快）' }, { value: 'high', label: '高' }]} />
                    </Group>
                  </>
                )}
                <div>
                  <Switch checked={settings.hardware_encoding ?? true} onChange={(v) => void run(() => saveSettings({ hardware_encoding: v }), '保存设置失败')}
                    label="使用显卡编码（更快）" />
                  <p className="mt-1 text-xs text-muted">有可用的显卡编码器（NVIDIA / Intel / AMD，Mac 上烧录进视频时）就用它，否则或失败时自动改用 CPU。对画质不满意可以关掉。详细模式导出的视频也使用这个设置。</p>
                </div>
                <Field label="导出目录" hint="留空 = 每个项目自己的 exports 文件夹（~/.kara_align/projects/<项目>/exports）。设置后所有项目的导出视频和混音都写进这个目录。">
                  <ExportDirInput key={`e-${settings.export_dir}`} value={settings.export_dir ?? ''}
                    onSave={(v) => void run(() => saveSettings({ export_dir: v }), '保存设置失败')} />
                </Field>
              </CardBody>
            </Card>
          )}
          {tab === 'storage' && (
            <StorageCard />
          )}
          {tab === 'about' && (
            <UpdateCard enabled={settings.check_updates ?? true} />
          )}
        </div>
      </div>
    </div>
  );
}

/** How much the projects and the cache take; the dialog cleans them up. */
function StorageCard() {
  const [info, setInfo] = useState<StorageInfo | null>(null);
  const [open, setOpen] = useState(false);
  const refresh = () => void loadStorage().then(setInfo, () => undefined);
  useEffect(refresh, []);
  const total = info ? info.projects_size + info.cache.size + info.leftovers.size : null;
  return (
    <Card>
      <CardHeader icon={<HardDrive className="size-4" />} title="存储空间" help={<HelpButton k="storage" />}
        description="每首歌的项目里有视频、分离出的人声和伴奏、生成的视频，一首通常几百 MB。不需要的可以删掉。" />
      <CardBody className="flex flex-wrap items-center gap-3">
        <span className="text-[13px] text-muted">
          {info ? <>共占用 <b className="tabular text-fg">{fmtBytes(total)}</b>（{info.projects.length} 个项目）
            {info.disk.free != null && <> · 磁盘剩余 <b className="tabular text-fg">{fmtBytes(info.disk.free)}</b></>}</> : '读取中…'}
        </span>
        <Button size="sm" variant="secondary" className="ml-auto" onClick={() => setOpen(true)}>查看和清理</Button>
        <StorageDialog open={open} onOpenChange={(v) => { setOpen(v); if (!v) refresh(); }} />
      </CardBody>
    </Card>
  );
}

/** The version, and whether a newer one is out (asked from GitHub; can be turned off). */
function UpdateCard({ enabled }: { enabled: boolean }) {
  const info = useUpdate((s) => s.info);
  const current = useApp((s) => s.info?.version);
  const [checking, setChecking] = useState(false);
  const checkNow = () => run(async () => {
    setChecking(true);
    try {
      const r = await loadUpdate(true);
      if (r.error && !r.latest) toast('warn', '无法检查新版本', '连不上 GitHub，稍后再试');
      else toast(r.newer ? 'info' : 'ok', r.newer ? `有新版本 ${r.latest}` : '已经是最新版本', r.newer ? updateHowTo(r) : undefined, r.newer ? 8000 : 3000);
    } finally {
      setChecking(false);
    }
  }, '检查失败');
  return (
    <Card>
      <CardHeader icon={<ArrowUpCircle className="size-4" />} title="更新" description={`当前版本 v${current ?? '…'}${info?.newer && info.latest ? ` · 最新 v${info.latest}` : ''}`} />
      <CardBody className="space-y-3">
        <Switch checked={enabled} onChange={(v) => void run(() => saveSettings({ check_updates: v }), '保存设置失败')}
          label="打开时检查新版本（只读取 GitHub 上最新版本的版本号）" />
        <div className="flex flex-wrap items-center gap-3">
          <Button size="sm" variant="secondary" loading={checking} onClick={() => void checkNow()}>立即检查</Button>
          <DiagnosticsButton size="sm" label="复制诊断信息（反馈问题时附上）" />
          <Button size="sm" variant="ghost" onClick={() => { resetTips(); toast('ok', '使用提示会重新显示'); }}>重新显示使用提示</Button>
          {info?.newer && <span className="text-xs text-muted">{updateHowTo(info)}</span>}
        </div>
      </CardBody>
    </Card>
  );
}

/** The complete default subtitle style of new tasks, with the few knobs people change most. */
/** The complete subtitle style of new tasks (the same panel as the detailed mode). */
function AsrSettingsCard({ s, onSave }: { s: Simple; onSave: (patch: Partial<Simple>) => void }) {
  const [presets, setPresets] = useState<AsrPresetInfo[]>([]);
  const [dlJob, setDlJob] = useState<Job | null>(null);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const [dlError, setDlError] = useState<string | null>(null);
  const [downloadSource, setDownloadSource] = useState<AsrDownloadSource>(s.asr_download_source ?? 'auto');
  const [customEndpoint, setCustomEndpoint] = useState<string>(s.asr_custom_endpoint ?? '');
  const presetName = s.asr_preset ?? 'mms-dict';
  const device = s.asr_device ?? 'auto';
  const aliveRef = useRef(true);
  const cancellingRef = useRef<string | null>(null);
  const terminalJobsRef = useRef<Map<string, Job>>(new Map());
  const pollingDlIdRef = useRef<string | null>(null);

  useEffect(() => {
    aliveRef.current = true;
    return () => { aliveRef.current = false; };
  }, []);

  useEffect(() => {
    setDownloadSource(s.asr_download_source ?? 'auto');
    setCustomEndpoint(s.asr_custom_endpoint ?? '');
  }, [s.asr_download_source, s.asr_custom_endpoint]);

  const load = useCallback(async () => {
    try {
      const list = await api.get<AsrPresetInfo[]>('/api/asr/presets');
      if (aliveRef.current) setPresets(list);
    } catch { /* ignore */ }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const current = presets.find((p) => p.name === presetName) ?? null;
  const downloading = !!dlJob && isLiveJob(dlJob);

  const clearCancellingIf = useCallback((jobId: string) => {
    if (cancellingRef.current === jobId) cancellingRef.current = null;
    setCancellingId((id) => (id === jobId ? null : id));
  }, []);

  const updateDlJob = useCallback((j: Job) => {
    if (terminalJobsRef.current.has(j.id) && isLiveJob(j)) return;
    if (!isLiveJob(j)) {
      terminalJobsRef.current.set(j.id, j);
      clearCancellingIf(j.id);
    }
    setDlJob(j);
  }, [clearCancellingIf]);

  const followDownloadJob = useCallback(async (initial: Job, presetLabel: string) => {
    if (pollingDlIdRef.current === initial.id) return;
    pollingDlIdRef.current = initial.id;
    let cur: Job | null = null;
    try {
      cur = await pollJobWithRetry(initial, {
        aliveRef,
        terminalJobsRef,
        onUpdate: updateDlJob,
        intervalMs: 450,
        maxErrors: 3,
      });
    } catch (err) {
      if (aliveRef.current) setDlJob(null);
      throw err;
    } finally {
      if (pollingDlIdRef.current === initial.id) pollingDlIdRef.current = null;
    }
    if (!cur || !aliveRef.current) return;
    if (cur.status === 'succeeded') {
      toast('ok', '语音识别模型下载完成', presetLabel);
      await load();
    } else if (cur.status === 'failed') {
      setDlError(readableError(cur.error || '下载失败'));
    } else if (cur.status === 'cancelled') {
      toast('info', '已取消模型下载');
    }
  }, [load, updateDlJob]);

  useEffect(() => {
    if (!current?.requires_download) return;
    let cancelled = false;
    void api.get<Job[]>('/api/asr/jobs')
      .then((list) => {
        if (cancelled || !aliveRef.current || !Array.isArray(list)) return;
        const live = list.find(
          (j) => j.kind === 'asr-download' && isLiveJob(j) && j.meta?.preset === presetName,
        );
        if (live) {
          updateDlJob(live);
          void followDownloadJob(live, current.label ?? presetName).catch((err: any) => {
            if (aliveRef.current) setDlError(readableError(err?.message ?? '查询下载状态失败'));
          });
        }
      })
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, [presetName, current?.requires_download, current?.label, updateDlJob, followDownloadJob]);

  const handleSourceChange = (src: AsrDownloadSource, ep: string) => {
    setDownloadSource(src);
    setCustomEndpoint(ep);
    setDlError(null);
    if (src !== 'custom') {
      onSave({ asr_download_source: src });
    }
  };

  const download = (sourceOverride?: AsrDownloadSource) => run(async () => {
    setDlError(null);
    cancellingRef.current = null;
    setCancellingId(null);
    const effectiveSource = sourceOverride ?? downloadSource;
    if (sourceOverride) setDownloadSource(sourceOverride);
    if (effectiveSource === 'custom' && customEndpoint.trim()) {
      onSave({ asr_download_source: 'custom', asr_custom_endpoint: customEndpoint.trim() });
    }
    const body: Record<string, unknown> = { preset: presetName, source: effectiveSource };
    if (effectiveSource === 'custom' && customEndpoint.trim()) {
      body.custom_endpoint = customEndpoint.trim();
    }
    const initial = await api.post<Job>('/api/asr/download', body);
    await followDownloadJob(initial, current?.label ?? presetName);
  }, '下载模型失败');

  const cancelDownload = async (job: Job) => {
    if (cancellingRef.current === job.id || cancellingId === job.id) return;
    cancellingRef.current = job.id;
    setCancellingId(job.id);
    try {
      const j = await api.post<Job>(`/api/jobs/${job.id}/cancel`, {});
      if (!aliveRef.current) return;
      updateDlJob(j);
    } catch (e: any) {
      if (!aliveRef.current) return;
      try {
        const latest = await api.get<Job>(`/api/jobs/${job.id}`);
        if (!aliveRef.current) return;
        if (!isLiveJob(latest)) {
          updateDlJob(latest);
          return;
        }
      } catch { /* fall through */ }
      clearCancellingIf(job.id);
      toast('error', '取消失败', readableError(e?.message ?? e));
    }
  };

  return (
    <Card>
      <CardHeader icon={<Headphones className="size-4" />} title="本地听音注音（日语 ASR）"
        description="按歌曲人声实际发音识别读音（当て字、多音字），支持本地离线运行。可在“制作”页按需开启，或对已完成的任务点“听音重标”。" />
      <CardBody className="space-y-4">
        <Switch checked={s.audio_readings ?? false} onChange={(v) => onSave({ audio_readings: v })}
          label="新任务默认开启“听音注音”（自动采用高置信度改动）" />
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="默认识别模型" hint={current?.notes}>
            <div className="flex items-center gap-2">
              <Select aria-label="默认识别模型" value={presetName} disabled={downloading}
                onChange={(e) => { setDlError(null); onSave({ asr_preset: e.target.value }); }}>
                {presets.length === 0 ? (
                  <option value={presetName}>{presetName}</option>
                ) : presets.map((p) => (
                  <option key={p.name} value={p.name}>{p.label}（{p.size_hint}）</option>
                ))}
              </Select>
              {current && (
                <Badge tone={current.downloaded ? 'ok' : 'warn'}>
                  {current.requires_download ? (current.downloaded ? '已就绪' : '未下载') : '免下载'}
                </Badge>
              )}
            </div>
          </Field>
          <Group label="推理设备">
            <Segmented<'auto' | 'cpu'> label="推理设备" value={device} onChange={(v) => onSave({ asr_device: v })}
              options={[{ value: 'auto', label: '自动（GPU / MPS）' }, { value: 'cpu', label: '仅 CPU' }]} />
          </Group>
        </div>
        {current && current.requires_download && !current.downloaded && (
          <div className="flex flex-wrap items-center gap-3">
            <Button size="sm" variant="soft" icon={<Download className="size-4" />} loading={downloading} onClick={() => void download()}>
              预先下载 {current.label}
            </Button>
            {downloading && dlJob && (
              <div className="flex min-w-48 flex-1 items-center gap-2">
                <Loader2 className="size-4 animate-spin text-accent" />
                <Progress value={dlJob.progress} className="flex-1" label="下载进度" />
                <span className="text-xs text-muted">
                  {cancellingId === dlJob.id ? '正在取消…' : dlJob.message}
                </span>
                <Button size="xs" variant="ghost" disabled={cancellingId === dlJob.id}
                  onClick={() => void cancelDownload(dlJob)}>
                  {cancellingId === dlJob.id ? '正在取消…' : '取消'}
                </Button>
              </div>
            )}
          </div>
        )}
        {current && current.requires_download && (
          <AsrModelSetupPanel
            preset={current}
            downloading={downloading}
            downloadSource={downloadSource}
            customEndpoint={customEndpoint}
            onSourceChange={handleSourceChange}
            onDownload={(src) => void download(src)}
            downloadError={dlError}
            onPresetsChanged={load}
          />
        )}
      </CardBody>
    </Card>
  );
}

function DefaultStyleCard({ style }: { style: KaraokeStyle }) {
  const projects = useApp((s) => s.projects);
  const [draft, setDraft] = useState(style);
  const [fonts, setFonts] = useState<{ default: string; families: FontFamily[] }>({ default: '', families: [] });
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => { void run(async () => setFonts(await api.get('/api/fonts'))); }, []);
  useEffect(() => { if (!projects.length) void run(() => loadProjects()); }, [projects.length]);
  // follow the saved settings unless an edit is still on its way
  useEffect(() => { if (!pending.current) setDraft(style); }, [style]);

  const change = (next: KaraokeStyle) => {
    setDraft(next);
    if (pending.current) clearTimeout(pending.current);
    pending.current = setTimeout(() => {
      pending.current = null;
      void run(() => saveSettings({ simple: { karaoke: next } }), '保存设置失败');
    }, 500);
  };
  const copyFrom = (pid: string) => run(async () => {
    const k = await api.get<KaraokeStyle>(`/api/projects/${pid}/karaoke`);
    change({ ...k, output: draft.output });
    toast('ok', '已使用该项目的字幕样式');
  }, '读取项目样式失败');

  return (
    <Card>
      <CardHeader icon={<Subtitles className="size-4" />} title="字幕样式（第 4 步的“设置里的样式”）" help={<HelpButton k="settings.style" />}
        description="第 4 步选“设置里的样式”时完整使用这套样式；选“模版配色”时使用它的布局、字号、时间等，配色和荧光由模版决定。可以保存成预设，随时切换。" />
      <CardBody className="space-y-3 pt-3">
        <StylePanel style={draft} onChange={change} fonts={fonts.families} defaultFont={fonts.default}
          storageKey="simple" />
        <div className="flex flex-wrap items-center gap-3 border-t border-line pt-3 text-[13px]">
          <span className="text-muted">使用某个项目调好的样式</span>
          <Select aria-label="从项目复制样式" value="" className="max-w-72" onChange={(e) => e.target.value && copyFrom(e.target.value)}>
            <option value="">选择项目…</option>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </Select>
        </div>
      </CardBody>
    </Card>
  );
}

function Group({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div role="group" aria-label={label} className="flex flex-col items-start gap-1.5">
      <span className="text-[13px] font-medium text-fg">{label}</span>
      {children}
      {hint && <span className="text-xs text-muted">{hint}</span>}
    </div>
  );
}
