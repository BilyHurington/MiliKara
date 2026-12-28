// Step 7: karaoke subtitles — presets, settings, a live libass preview at any
// moment, ASS download and one-click burn-in.

import { ArrowRight, ChevronLeft, ChevronRight, Crosshair, Disc3, Download, Film, Flame, Image as ImageIcon, Loader2, Sparkles, Subtitles, Trash2, Upload, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '@/lib/api';
import { fmtMs, fmtRelative, parseTime } from '@/lib/format';
import { isEnter, isEscape } from '@/lib/keys';
import type { AudioVersion, BurnedVideo, FontFamily, Job, KaraokePitch, KaraokeStyle, PictureInfo, ProjectView, SongInfo } from '@/lib/types';
import { PITCH_DEFAULTS, isSung } from '@/lib/types';
import { player } from '@/audio/player';
import { revealOnWaveform } from '@/audio/waveformRef';
import {
  cancelJob, ppath, resumeJobs, run, setPV, setStep, toast, trackJob, useActiveResult, useApp, useJob, useProject, useResult,
} from '@/store/app';
import { DownloadButton } from '@/components/DownloadButton';
import { RecentExports } from '@/components/RecentExports';
import {
  Badge, Button, Callout, Card, CardBody, CardHeader, ConfirmButton, EmptyState, Input, MultiToggle, PageHeader, Progress, Segmented, Select, SliderField, Tip,
} from '@/components/ui';
import { StylePanel } from '@/components/karaoke/StylePanel';
import { PitchPanel } from '@/components/karaoke/PitchPanel';
import { BACKGROUND_ACCEPT } from '@/pages/input/AudioCard';
import { setSimpleDefault } from '@/store/simple';
import { countdownPlan } from '@/lib/countdown';
import { useFitHeight } from '@/lib/useFitHeight';
import { singersSettled } from '@/store/singers';
import { BACKGROUND_VIDEO_HINT, INTRO } from '@/lib/guide';
import { HelpButton } from '@/components/guide/Help';

interface LineSpan { id: string; index: number; text: string; start: number; end: number; countdown: boolean | null }

/** The current playhead as `m:ss.000` — the splice range fields' format. */
function fmtPlayhead(): string {
  const total = Math.max(0, Math.round(player.positionMs()));
  const m = Math.floor(total / 60000);
  const s = Math.floor((total % 60000) / 1000);
  return `${m}:${String(s).padStart(2, '0')}.${String(total % 1000).padStart(3, '0')}`;
}

export function KaraokePage() {
  const project = useProject()!;
  // subtitles, preview, ASS and the video always use the project's current (active) result
  const result = useActiveResult();
  const viewed = useResult();
  const [style, setStyle] = useState<KaraokeStyle | null>(project.karaoke ?? null);
  const [fonts, setFonts] = useState<{ default: string; families: FontFamily[] }>({ default: '', families: [] });
  const [songInfo, setSongInfo] = useState<SongInfo | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [trimBackgroundStart, setTrimBackgroundStart] = useState(false);
  const [backgroundOffset, setBackgroundOffset] = useState('0.5');
  const [backgroundOffsetUnit, setBackgroundOffsetUnit] = useState<'s' | 'ms'>('s');
  const [backgroundStretch, setBackgroundStretch] = useState('1');
  const parsedBackgroundOffset = backgroundOffset.trim() ? Number(backgroundOffset) : NaN;
  const parsedBackgroundStretch = backgroundStretch.trim() ? Number(backgroundStretch) : NaN;
  const picture = usePicture();
  const applyTiming = trimBackgroundStart && picture.source === 'background' && picture.kind === 'video';
  const backgroundOffsetS = applyTiming
    ? Number.isFinite(parsedBackgroundOffset) ? parsedBackgroundOffset / (backgroundOffsetUnit === 'ms' ? 1000 : 1) : null
    : 0;
  // 1 = the video's own tempo; >1 plays it slower so a live take follows the song
  const backgroundStretchValue = applyTiming
    ? Number.isFinite(parsedBackgroundStretch) && parsedBackgroundStretch >= 0.5 && parsedBackgroundStretch <= 2
      ? parsedBackgroundStretch
      : null
    : 1;
  const dirty = useRef(false);
  const pid = project.id;
  const styleCol = useFitHeight();

  useEffect(() => { void resumeJobs(pid); }, [pid]);  // a video made while this page was closed keeps its download link

  useEffect(() => {
    let stop = false;
    setLoadError(null);
    // fonts and song data are optional: the page works without them; only the style is needed
    // (after the 演唱者 page's last change of the singer list is saved)
    void singersSettled().then(() => Promise.allSettled([
      api.get<{ default: string; families: FontFamily[] }>('/api/fonts'),
      api.get<KaraokeStyle>(`/api/projects/${pid}/karaoke`),
      api.get<SongInfo>(`/api/projects/${pid}/karaoke/info`),
    ])).then(([f, k, info]) => {
      if (stop) return;
      if (f.status === 'fulfilled') setFonts(f.value);
      if (info.status === 'fulfilled') setSongInfo(info.value);
      if (k.status === 'fulfilled') {
        if (!dirty.current) setStyle(k.value);
      } else {
        const msg = k.reason?.message ?? String(k.reason);
        // keep working with the style the project view carried, if any
        setStyle((cur) => cur ?? project.karaoke ?? null);
        setLoadError(msg);
        if (project.karaoke) toast('warn', '读取字幕样式失败，暂用项目里的样式', msg);
      }
    });
    return () => { stop = true; };
  }, [pid, attempt]); // eslint-disable-line react-hooks/exhaustive-deps
  const saveInfoText = (text: string | null) => run(async () => {
    const out = await api.put<SongInfo>(`/api/projects/${pid}/karaoke/info`, { text });
    if (useApp.getState().pid === pid) setSongInfo(out);
  }, '保存歌曲信息失败');

  // autosave (debounced); exports and burn-in always use the saved style, so an edit still waiting
  // is saved at once when the page is left (switching step or mode) and before burning
  const pending = useRef<{ pid: string; style: KaraokeStyle } | null>(null);
  const inflight = useRef<Promise<unknown> | null>(null);
  const flush = useCallback(async () => {
    // saves go out one after another: a burn (or the next page) never sees an older style land last
    while (inflight.current || pending.current) {
      if (inflight.current) {
        await inflight.current.catch(() => undefined);
        continue;
      }
      const p = pending.current!;
      pending.current = null;
      const req = api.put(`/api/projects/${p.pid}/karaoke`, p.style);
      inflight.current = req;
      try {
        await req;
      } finally {
        inflight.current = null;
      }
    }
  }, []);
  useEffect(() => {
    if (!style || !dirty.current) return;
    pending.current = { pid: project.id, style };
    const t = setTimeout(() => { void run(flush, '保存字幕样式失败'); }, 600);
    return () => clearTimeout(t);
  }, [style]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { void run(flush, '保存字幕样式失败'); }, [flush]);

  const patch = (fn: (s: KaraokeStyle) => void) => {
    setStyle((prev) => {
      if (!prev) return prev;
      const next = structuredClone(prev);
      fn(next);
      dirty.current = true;
      return next;
    });
  };

  const change = (next: KaraokeStyle) => {
    dirty.current = true;
    setStyle(next);
  };

  const translated = useMemo(() => project.lyrics.lines.filter((l) => isSung(l) && l.translation?.trim()).length,
    [project.lyrics.lines]);
  const canFetch = project.sources.some((x) => (x.origin === 'netease' || x.origin === 'qq') && x.platform_song_id);
  const fetchTranslation = () => run(async () => {
    const pv = await api.post<ProjectView & { paired: number }>(ppath('/lyrics/fetch-translation'));
    setPV(pv);
    toast('ok', `已获取翻译：${pv.paired} 行`);
  }, '获取翻译失败');

  const resetCountdowns = () => run(async () => {
    for (const l of lines.filter((x) => x.countdown !== null)) {
      setPV(await api.patch<ProjectView>(ppath(`/lines/${l.id}`), { countdown: 'auto' }));
    }
  }, '恢复失败');

  const lines: LineSpan[] = useMemo(() => {
    if (!result) return [];
    const text = new Map(project.lyrics.lines.map((l, i) => [l.id, { t: l.text, i, cd: l.countdown ?? null }]));
    return result.lines
      .filter((l) => l.start_ms !== null && l.end_ms !== null && text.has(l.line_id))
      .map((l) => ({ id: l.line_id, index: (text.get(l.line_id)?.i ?? 0) + 1, text: text.get(l.line_id)?.t ?? '', start: l.start_ms!, end: l.end_ms!,
        countdown: text.get(l.line_id)?.cd ?? null }))
      .sort((a, b) => a.start - b.start);
  }, [result, project.lyrics.lines]);

  if (!result) {
    return (
      <>
        <Header />
        <EmptyState icon={<Subtitles className="size-5" />} title="还没有对齐结果"
          description="卡拉OK字幕使用逐发音单元时间，请先完成对齐。"
          action={<Button variant="primary" onClick={() => setStep('align')} icon={<ArrowRight className="size-4" />}>去对齐</Button>} />
      </>
    );
  }
  if (!style) {
    return (
      <>
        <Header />
        {loadError ? (
          <Callout tone="danger" title="读取字幕样式失败" actions={<Button size="sm" onClick={() => setAttempt((n) => n + 1)}>重试</Button>}>
            {loadError}
          </Callout>
        ) : (
          <div className="flex items-center gap-2 text-sm text-muted" role="status"><Loader2 className="size-4 animate-spin" />加载中…</div>
        )}
      </>
    );
  }

  return (
    <>
      <Header />
      {viewed && viewed.id !== result.id && (
        <Callout tone="info" className="mb-4" title="字幕使用项目的当前结果"
          actions={<Button size="sm" variant="secondary" onClick={() => setStep('align')}>去“对齐”切换当前结果</Button>}>
          你在“人工检查”里看的是另一个结果；这里的预览、ASS 字幕和生成的视频都按当前结果（对齐页标 ● 当前 的那个）生成。
        </Callout>
      )}
      {result.stale && <Callout tone="warn" className="mb-4" title="当前对齐结果已过期">{result.stale_reason}。字幕仍按该结果生成。</Callout>}
      <SingersNote style={style} />
      <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(300px,340px)] xl:grid-cols-[minmax(0,1fr)_380px]">
        <div className="min-w-0 space-y-6">
          <PreviewCard style={style} lines={lines} refreshKey={`${songInfo?.text ?? ''}|${lines.map((l) => l.countdown ?? '').join()}`}
            backgroundOffsetS={backgroundOffsetS} backgroundStretch={backgroundStretchValue} />
          <BurnCard style={style} patch={patch} beforeBurn={flush} trimBackgroundStart={trimBackgroundStart}
            onTrimBackgroundStart={setTrimBackgroundStart} backgroundOffsetS={backgroundOffsetS}
            backgroundOffset={backgroundOffset} onBackgroundOffsetChange={setBackgroundOffset}
            backgroundOffsetUnit={backgroundOffsetUnit} onBackgroundOffsetUnitChange={setBackgroundOffsetUnit}
            backgroundStretch={backgroundStretch} backgroundStretchValue={backgroundStretchValue} onBackgroundStretchChange={setBackgroundStretch} />
          <RecentExports jobKinds={['burn']} match={(n) => /-karaoke.*\.(mp4|mkv|mov)$/i.test(n)} first={3}
            title="导出过的视频" description="这个项目生成过的带字幕视频，最新的在前。" />
        </div>
        {/* next to the preview from 1024 px on (not below the burn card), sticky while scrolling */}
        <SideColumn style={style} change={change} fonts={fonts} songInfo={songInfo} saveInfoText={saveInfoText}
          translated={translated} canFetch={canFetch} fetchTranslation={fetchTranslation}
          countdownLines={{ overrides: lines.filter((l) => l.countdown !== null).length, onReset: resetCountdowns }}
          styleCol={styleCol} />
      </div>
    </>
  );
}

/** Songs with several singers: who sings is set on the 演唱者 page (a line here when it is in use). */
/** Right column: the subtitle style panel, switchable with the pitch-overlay panel. */
function SideColumn({ style, change, fonts, songInfo, saveInfoText, translated, canFetch, fetchTranslation, countdownLines, styleCol }: {
  style: KaraokeStyle; change: (next: KaraokeStyle) => void;
  fonts: { default: string; families: FontFamily[] };
  songInfo: SongInfo | null; saveInfoText: (text: string | null) => void;
  translated: number; canFetch: boolean; fetchTranslation: () => void;
  countdownLines: { overrides: number; onReset: () => void };
  styleCol: React.Ref<HTMLDivElement>;
}) {
  const [panel, setPanel] = useState<'style' | 'pitch'>('style');
  return (
    <div ref={styleCol} className="min-w-0 space-y-6 lg:sticky lg:top-4 lg:flex lg:max-h-[var(--fit-h)] lg:flex-col">
      <Card className="lg:flex lg:min-h-0 lg:flex-col">
        <CardHeader title={panel === 'style' ? '字幕样式' : '音高显示'}
          help={panel === 'style' ? <HelpButton k="karaoke.style" /> : undefined} />
        <CardBody className="pt-3 lg:flex lg:min-h-0 lg:flex-1 lg:flex-col">
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <Segmented size="sm" label="右侧面板" value={panel} onChange={setPanel}
              options={[{ value: 'style', label: '字幕样式' }, { value: 'pitch', label: '音高显示' }]} />
            {panel === 'style' && (
              <Tip content="极简模式之后的任务完整使用这套样式（配色、布局、注音、翻译、歌曲信息、时间与特效）：第 4 步会切到“设置里的样式”，注音、翻译、歌曲信息跟随这套样式">
                <Button size="xs" variant="ghost" icon={<Sparkles className="size-3.5" />} className="ml-auto"
                  onClick={() => run(async () => { await setSimpleDefault(style); toast('ok', '已设为极简模式默认样式', '第 4 步已改为使用“设置里的样式”'); }, '保存失败')}>
                  设为极简默认
                </Button>
              </Tip>
            )}
          </div>
          {panel === 'style' ? (
            <StylePanel style={style} onChange={change} fonts={fonts.families} defaultFont={fonts.default}
              storageKey="detail" fill
              translation={{ lines: translated, onFetch: canFetch ? fetchTranslation : undefined }}
              countdownLines={countdownLines}
              songInfo={{ data: songInfo, onText: (t) => void saveInfoText(t) }} />
          ) : (
            <PitchPanel style={style} onChange={change} />
          )}
        </CardBody>
      </Card>
    </div>
  );
}

function SingersNote({ style }: { style: KaraokeStyle }) {
  const project = useProject()!;
  const n = style.singers?.members.length ?? 0;
  if (!n) return null;
  const lines = project.lyrics.lines.filter((l) => (l.singers?.length ?? 0) || (l.singer_spans?.length ?? 0)).length;
  return (
    <div className="mb-4 flex flex-wrap items-center gap-2 rounded-xl border border-line px-4 py-2.5 text-[13px] text-muted">
      <span className="flex -space-x-1">{style.singers!.members.map((m, i) => (
        <span key={i} className="size-3.5 rounded-full ring-2 ring-surface" style={{ background: m.color }} />
      ))}</span>
      <span className="min-w-0 flex-1">{n} 位演唱者 · {lines} 行已指定：这些部分用各自的颜色显示，其余用下面的配色。</span>
      <Button size="xs" variant="ghost" onClick={() => setStep('singers')}>去“演唱者”页</Button>
    </div>
  );
}

function Header() {
  return (
    <PageHeader
      eyebrow="第 8 步（可选）"
      title="卡拉OK字幕"
      description={INTRO.karaoke}
      actions={<Button onClick={() => setStep('export')} icon={<ArrowRight className="size-4" />}>下一步：导出</Button>}
    />
  );
}

// ------------------------------------------------------------------ preview

function PreviewCard({ style, lines, refreshKey, backgroundOffsetS, backgroundStretch }: {
  style: KaraokeStyle; lines: LineSpan[]; refreshKey: string; backgroundOffsetS: number | null;
  backgroundStretch: number | null;
}) {
  const [lineIdx, setLineIdx] = useState(0);
  const [pct, setPct] = useState(40);
  const [custom, setCustom] = useState<number | null>(null);
  const [bg, setBg] = useState<'auto' | 'black'>('auto');
  const [url, setUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [timeDraft, setTimeDraft] = useState<string | null>(null);
  const [clipUrl, setClipUrl] = useState<string | null>(null);
  const [clipBusy, setClipBusy] = useState(false);
  const [clipError, setClipError] = useState<string | null>(null);
  const [clipSpeed, setClipSpeed] = useState('1');
  const clipRef = useRef<HTMLVideoElement>(null);
  const clipAbort = useRef<AbortController | null>(null);

  const line = lines[Math.min(lineIdx, Math.max(0, lines.length - 1))];
  const plan = useMemo(() => countdownPlan(lines, style.countdown), [lines, style.countdown]);
  const t = custom ?? (line ? Math.round(line.start + (line.end - line.start) * pct / 100) : 0);
  // the burn-in audio setting lives in the style but does not change the picture
  const lookKey = JSON.stringify({ ...style, output: undefined });
  const pic = usePicture();
  const w = pic.width;
  const h = pic.height;
  const picKey = JSON.stringify(pic);

  useEffect(() => {
    clipAbort.current?.abort();
    setClipBusy(false);
    setClipUrl(null);
    setClipError(null);
    return () => { clipAbort.current?.abort(); };
  }, [lookKey, t, bg, refreshKey, picKey, backgroundOffsetS, backgroundStretch]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { if (clipUrl) URL.revokeObjectURL(clipUrl); }, [clipUrl]);

  const makeClip = async () => {
    if (backgroundOffsetS === null || backgroundStretch === null) return;
    clipAbort.current?.abort();
    const controller = new AbortController();
    clipAbort.current = controller;
    setClipBusy(true);
    setClipError(null);
    try {
      const res = await fetch(ppath('/karaoke/preview-clip'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: controller.signal,
        body: JSON.stringify({ style, t_ms: t, background: bg,
          background_offset_s: backgroundOffsetS, background_stretch: backgroundStretch }),
      });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail ?? `HTTP ${res.status}`);
      const objectUrl = URL.createObjectURL(await res.blob());
      if (controller.signal.aborted) { URL.revokeObjectURL(objectUrl); return; }
      setClipUrl(objectUrl);
    } catch (e: any) {
      if (!controller.signal.aborted) setClipError(e.message);
    } finally {
      if (clipAbort.current === controller) setClipBusy(false);
    }
  };

  useEffect(() => {
    if (backgroundOffsetS === null) {
      setError('背景视频偏移量请输入有效数字');
      setLoading(false);
      return;
    }
    if (backgroundStretch === null) {
      setError('背景视频拉伸请输入 0.5–2 之间的数字');
      setLoading(false);
      return;
    }
    let cancelled = false;
    const timer = setTimeout(async () => {
      setLoading(true);
      try {
        const res = await fetch(ppath('/karaoke/preview'), {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            style, t_ms: t, background: bg, background_offset_s: backgroundOffsetS, background_stretch: backgroundStretch,
          }),
        });
        if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail ?? `HTTP ${res.status}`);
        const blob = await res.blob();
        if (cancelled) return;
        // build the URL outside the state updater: a throw here must not crash React's render
        const objectUrl = URL.createObjectURL(blob);
        setUrl((old) => { if (old) URL.revokeObjectURL(old); return objectUrl; });
        setError(null);
      } catch (e: any) {
        if (!cancelled) setError(e.message);
      } finally {
        if (!cancelled) setLoading(false);
      }
    }, 350);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [lookKey, t, bg, refreshKey, picKey, backgroundOffsetS, backgroundStretch]); // eslint-disable-line react-hooks/exhaustive-deps

  const go = (i: number) => { setCustom(null); setLineIdx(Math.max(0, Math.min(lines.length - 1, i))); };
  const followPlayhead = () => {
    const ms = Math.round(player.positionMs());
    setCustom(ms);
    const i = lines.findIndex((l) => ms < l.end);
    if (i >= 0) setLineIdx(i);
  };
  const listen = () => {
    if (!line) return;
    clipRef.current?.pause();
    revealOnWaveform(line.start, line.end);
    player.playRange(line.start, line.end, { loop: true, padMs: 400 });
  };

  return (
    <Card>
      <CardHeader icon={<Subtitles className="size-4" />} title="预览" help={<HelpButton k="karaoke.preview" />}
        description={`${w}×${h} · ${pictureLabel(pic)} · 动态预览使用原曲，画面长边最多 960 px`}
        actions={pic.source !== 'black' ? (
          <Segmented size="sm" label="预览背景" value={bg} onChange={setBg}
            options={[{ value: 'auto', label: pic.source === 'background' ? '背景' : '视频画面' }, { value: 'black', label: '纯黑' }]} />
        ) : undefined} />
      <CardBody className="space-y-4">
        <div className="relative overflow-hidden rounded-xl bg-black ring-1 ring-line" style={{ aspectRatio: `${w} / ${h}` }}>
          {clipUrl ? <video ref={clipRef} src={clipUrl} controls loop playsInline aria-label="有声动态字幕预览" onPlay={() => player.pause()}
            className="absolute inset-0 size-full object-contain" onLoadedMetadata={(e) => { e.currentTarget.playbackRate = Number(clipSpeed); }} />
            : url && <img src={url} alt={`${fmtMs(t)} 的字幕预览`} className="absolute inset-0 size-full object-contain" />}
          {loading && !clipUrl && (
            <div className="absolute top-3 right-3 flex items-center gap-1.5 rounded-full bg-black/60 px-2.5 py-1 text-xs text-white/80">
              <Loader2 className="size-3.5 animate-spin" />渲染中
            </div>
          )}
          {error && !clipUrl && <div className="absolute inset-x-3 bottom-3 rounded-lg bg-danger/90 px-3 py-2 text-xs text-white">{error}</div>}
          {!clipUrl && <div className="absolute bottom-3 left-3 rounded-md bg-black/60 px-2 py-0.5 font-mono text-xs text-white/85">{fmtMs(t)}</div>}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="secondary" loading={clipBusy} disabled={backgroundOffsetS === null || backgroundStretch === null}
            onClick={() => void makeClip()}>生成有声动态预览（原曲 · 最多 5 秒）</Button>
          {clipUrl && <Select aria-label="动态预览速度" value={clipSpeed} onChange={(e) => {
            setClipSpeed(e.target.value); if (clipRef.current) clipRef.current.playbackRate = Number(e.target.value);
          }}><option value="0.5">0.5×</option><option value="0.75">0.75×</option><option value="1">1×</option><option value="1.25">1.25×</option><option value="1.5">1.5×</option></Select>}
          {clipUrl && <Button size="sm" variant="ghost" onClick={() => setClipUrl(null)}>返回单帧</Button>}
          {clipError && <span role="alert" className="text-xs text-danger">{clipError}</span>}
        </div>

        {lines.length > 0 && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" variant="ghost" icon={<ChevronLeft className="size-4" />} disabled={lineIdx <= 0 && custom === null} onClick={() => go(lineIdx - 1)}>上一行</Button>
              <Select className="min-w-0 flex-1" value={String(lineIdx)} onChange={(e) => go(Number(e.target.value))} aria-label="预览歌词行">
                {lines.map((l, i) => <option key={l.id} value={i}>{l.index}. {l.text}（{fmtMs(l.start, false)}）</option>)}
              </Select>
              <Button size="sm" variant="ghost" onClick={() => go(lineIdx + 1)} disabled={lineIdx >= lines.length - 1}>下一行<ChevronRight className="size-4" /></Button>
            </div>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
              <div className="min-w-64 flex-1">
                <SliderField name="行内进度" label={<span className="text-muted">行内进度</span>} value={pct}
                  onChange={(v) => { setCustom(null); setPct(v); }} />
              </div>
              {timeDraft === null ? (
                <Tip content="输入具体时间（如 1:02.345）">
                  <button className="focus-ring rounded-md px-1.5 py-1 font-mono text-sm hover:bg-surface-2" onClick={() => setTimeDraft(fmtMs(t))}>{fmtMs(t)}</button>
                </Tip>
              ) : (
                <Input autoFocus className="h-8 w-32 font-mono" value={timeDraft} aria-label="预览时间"
                  onChange={(e) => setTimeDraft(e.target.value)}
                  onBlur={(e) => { const v = parseTime(e.currentTarget.value); setTimeDraft(null); if (v !== null) setCustom(v); }}
                  onKeyDown={(e) => { if (isEnter(e)) e.currentTarget.blur(); if (isEscape(e)) setTimeDraft(null); }} />
              )}
              <Tip content="使用播放器当前位置"><Button size="sm" variant="ghost" icon={<Crosshair className="size-4" />} onClick={followPlayhead}>播放头</Button></Tip>
              <Button size="sm" variant="ghost" onClick={listen}>试听本行</Button>
              {line && <LineCountdown line={line} plan={plan.get(line.id)} onShow={() => setCustom(Math.max(0, line.start - style.timing.advance_ms - 1500))} />}
              {style.info.enabled && (
                <Tip content="跳到开头歌曲信息完全显示的时刻">
                  <Button size="sm" variant="ghost" onClick={() => setCustom(style.info.start_ms + 1200)}>看歌曲信息</Button>
                </Tip>
              )}
            </div>
          </div>
        )}
        {style.ruby.enabled && style.ruby.script === 'romaji' && (
          <p className="text-xs text-muted">罗马音按固定的平文式规则生成（与对齐使用的拼写一致）。</p>
        )}
      </CardBody>
    </Card>
  );
}

/** This line's countdown dots: as the style's rules say, or always / never (a small select; rarely used). */
function LineCountdown({ line, plan, onShow }: {
  line: LineSpan; plan: { auto: boolean; on: boolean } | undefined; onShow: () => void;
}) {
  const value = line.countdown === null ? 'auto' : line.countdown ? 'on' : 'off';
  const save = (v: string) => run(async () => {
    setPV(await api.patch<ProjectView>(ppath(`/lines/${line.id}`), { countdown: v }));
  }, '设置倒计时失败');
  return (
    <span className="inline-flex items-center gap-1">
      <Select aria-label="本行倒计时" className="h-8 w-auto text-xs" value={value} onChange={(e) => void save(e.target.value)}>
        <option value="auto">倒计时：自动（{plan?.auto ? '有' : '无'}）</option>
        <option value="on">倒计时：显示</option>
        <option value="off">倒计时：不显示</option>
      </Select>
      {plan?.on && <Tip content="跳到这一行的倒计时"><Button size="sm" variant="ghost" onClick={onShow}>看倒计时</Button></Tip>}
    </span>
  );
}

// ------------------------------------------------------------------ picture (background / video / black)

function usePicture(): PictureInfo {
  const project = useProject();
  const pic = useApp((s) => s.pv?.view.picture);
  // (older servers: no picture in the view)
  return pic ?? { source: project?.video ? 'video' : 'black', width: project?.video?.width ?? 1920, height: project?.video?.height ?? 1080 };
}

function pictureLabel(pic: PictureInfo): string {
  if (pic.source === 'background') return pic.kind === 'video' ? '背景视频' : '背景图片';
  return pic.source === 'video' ? '原视频画面' : '纯黑背景';
}

/** Choose / replace / remove the picture or video shown behind the subtitles. */
function BackgroundControl({ pic }: { pic: PictureInfo }) {
  const project = useProject()!;
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const upload = (f: File) => run(async () => {
    setBusy(true);
    try {
      const fd = new FormData();
      fd.append('file', f, f.name);
      setPV(await api.put<ProjectView>(ppath('/background'), fd));
      toast('ok', '已设置背景', '预览和生成的视频都会使用它');
    } finally { setBusy(false); }
  }, '无法使用这个背景');
  const remove = () => run(async () => {
    setPV(await api.del<ProjectView>(ppath('/background')));
  }, '无法移除背景');
  const [coverBusy, setCoverBusy] = useState(false);
  const fromCover = () => run(async () => {
    setCoverBusy(true);
    try {
      setPV(await api.post<ProjectView>(ppath('/background/cover'), {}));
      toast('ok', '已用歌曲封面做背景', '按样式里「背景」的设定：全屏模糊或左右分栏');
    } finally { setCoverBusy(false); }
  }, '无法使用封面');
  const hasCover = useApp((s) => !!s.pv?.view.cover);
  const bg = project.background;
  return (
    <div className="space-y-1.5 text-xs text-subtle">
      {bg ? (
        <div className="flex min-w-0 items-center gap-1.5">
          <ImageIcon className="size-3.5 shrink-0" />
          <span className="min-w-0 truncate" title={bg.filename ?? ''}>{bg.filename}</span>
        </div>
      ) : (
        <div>{pic.source === 'video' ? '可以换成一张图片或一段视频' : '可以用一张图片或一段视频作为画面'}。{BACKGROUND_VIDEO_HINT}。</div>
      )}
      <div className="flex flex-wrap gap-1.5">
        <Button size="xs" variant="outline" loading={busy} icon={<Upload className="size-3.5" />} onClick={() => input.current?.click()}>
          {bg ? '更换背景' : '选择背景…'}
        </Button>
        {hasCover && (
          <Button size="xs" variant="outline" loading={coverBusy} icon={<Disc3 className="size-3.5" />} onClick={() => void fromCover()}
            title="取歌曲封面（来自音乐链接或歌曲文件本身），按样式里「背景」的设定做成全屏模糊或左右分栏">
            用歌曲封面
          </Button>
        )}
        {bg && <Button size="xs" variant="ghost" icon={<Trash2 className="size-3.5" />} onClick={() => void remove()}>
          移除{project.video ? '（回到原视频）' : ''}
        </Button>}
      </div>
      <input ref={input} type="file" accept={BACKGROUND_ACCEPT} className="hidden" aria-label="选择背景文件"
        onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ''; if (f) void upload(f); }} />
    </div>
  );
}

// ------------------------------------------------------------------ export / burn

function BurnCard({ style, patch, beforeBurn, trimBackgroundStart, onTrimBackgroundStart, backgroundOffsetS,
  backgroundOffset, onBackgroundOffsetChange, backgroundOffsetUnit, onBackgroundOffsetUnitChange,
  backgroundStretch, backgroundStretchValue, onBackgroundStretchChange }: {
  style: KaraokeStyle; patch: (fn: (s: KaraokeStyle) => void) => void; beforeBurn: () => Promise<void>;
  trimBackgroundStart: boolean; onTrimBackgroundStart: (value: boolean) => void;
  backgroundOffsetS: number | null; backgroundOffset: string; onBackgroundOffsetChange: (value: string) => void;
  backgroundOffsetUnit: 's' | 'ms'; onBackgroundOffsetUnitChange: (value: 's' | 'ms') => void;
  backgroundStretch: string; backgroundStretchValue: number | null; onBackgroundStretchChange: (value: string) => void;
}) {
  const view = useApp((s) => s.pv?.view);
  const pic = usePicture();
  const job = useJob('burn');
  const [background, setBackground] = useState<'auto' | 'black'>('auto');
  const [audios, setAudios] = useState<AudioVersion[]>(['original']);
  const [quality, setQuality] = useState<'standard' | 'high'>('standard');
  const [autoAligningBackground, setAutoAligningBackground] = useState(false);
  const [splice, setSplice] = useState(false);
  const [spliceMode, setSpliceMode] = useState<'auto' | 'manual'>('auto');
  const [spliceRanges, setSpliceRanges] = useState<{ start: string; end: string }[]>([]);
  // the latest finished video of this project (kept after leaving the page)
  const out = job?.status === 'succeeded' && job.output
    ? job.output as { url: string; filename: string; warnings: string[]; videos?: BurnedVideo[] } : null;
  // one video each sound (a job from before several versions: the one it made)
  const videos: { url: string; filename: string; label?: string }[] = out ? (out.videos ?? [out]) : [];
  const canMix = !!view?.audio.vocals?.available && !!view?.audio.instrumental?.available;
  const stemsOutdated = !!(view?.audio.vocals?.outdated || view?.audio.instrumental?.outdated);
  const noStems = stemsOutdated ? '分轨来自更换前的原曲：请先重新分离' : '需要先分离人声';
  const running = job && (job.status === 'queued' || job.status === 'running');
  const vocalPct = style.output?.vocal_keep_pct ?? 20;
  const setVocalPct = (v: number) => patch((s) => { s.output = { ...s.output, vocal_keep_pct: v }; });
  // the pitch overlay's look is part of the style (autosaved like the rest)
  const pitch: KaraokePitch = { ...PITCH_DEFAULTS, ...style.pitch };
  const pitchPatch = (fn: (p: KaraokePitch) => void) => patch((s) => {
    s.pitch = { ...PITCH_DEFAULTS, ...s.pitch };
    fn(s.pitch!);
  });

  const fillAutoGaps = () => run(async () => {
    const r = await api.get<{ gaps: { start: number; end: number; label: string }[]; rejected?: { label: string }[] }>(ppath('/karaoke/splice-gaps'));
    setSpliceRanges(r.gaps.map((g) => {
      const [start, end] = g.label.split('–');
      return { start, end };
    }));
    if (r.gaps.length === 0) toast('warn', '没有检测到超过 8 秒的无人声段，请手动添加');
    if (r.rejected?.length) toast('warn', '这些段落人声分轨里仍有歌声，已跳过不替换', r.rejected.map((x) => x.label).join('、'));
  }, '无法获取自动检测结果');

  const autoAlignBackground = () => run(async () => {
    setAutoAligningBackground(true);
    try {
      const s = await api.post<{
        stretch: number; offset_s: number; ratio: number; confident: boolean; reason: string;
        residual_ms: number | null; inliers: number; windows: number;
        background_onset_ms?: number; audio_onset_ms?: number;
      }>(ppath('/karaoke/background-sync/suggest'));
      if (!Number.isFinite(s.offset_s)) throw new Error('自动检测返回了无效偏移量');
      const stretch = Number.isFinite(s.stretch) && s.stretch > 0 ? s.stretch : 1;
      const shownOffset = backgroundOffsetUnit === 'ms' ? String(Math.round(s.offset_s * 1000)) : String(s.offset_s);
      onBackgroundOffsetChange(shownOffset);
      onBackgroundStretchChange(String(Math.round(stretch * 10000) / 10000));
      onTrimBackgroundStart(true);
      // ratio 0.96 means 100 s of song shows only 96 s of the video: the video runs fast
      const pct = 100 / (s.ratio || 1 / stretch) - 100;
      const tempo = Math.abs(pct) < 0.1 ? '背景视频与原曲速度一致'
        : `背景视频比原曲${pct > 0 ? '快' : '慢'} ${Math.abs(pct).toFixed(1)}%`;
      const detail = s.residual_ms === null
        ? `只按首个声音对齐：${fmtMs(s.background_onset_ms ?? 0)} ↔ 原曲 ${fmtMs(s.audio_onset_ms ?? 0)}。`
        : `${tempo}，已按 ${stretch.toFixed(4)} 倍拉伸画面；残差约 ${s.residual_ms} ms。`;
      toast('ok', '已自动对齐背景画面', `${detail}数值已填入，可继续手动微调。`);
      if (!s.confident && s.reason) toast('warn', '自动检测不太可靠', s.reason);
    } finally {
      setAutoAligningBackground(false);
    }
  }, '自动对齐失败');

  const start = () => run(async () => {
    if (backgroundOffsetS === null) throw new Error('背景视频偏移量请输入有效数字');
    if (backgroundStretchValue === null) throw new Error('背景视频拉伸请输入 0.5–2 之间的数字');
    await beforeBurn();  // the burn uses the saved style: save the latest edit first
    const body: Record<string, unknown> = {
      background, audios, quality, vocal_keep_pct: vocalPct, splice, pitch_overlay: pitch.enabled,
      background_offset_s: backgroundOffsetS, background_stretch: backgroundStretchValue,
    };
    if (splice && spliceMode === 'manual') {
      body.splice_ranges = spliceRanges.filter((r) => r.start.trim() && r.end.trim()).map((r) => [r.start.trim(), r.end.trim()]);
    }
    const j = await api.post<Job>(ppath('/karaoke/burn'), body);
    trackJob(j, { label: audios.length > 1 ? `生成 ${audios.length} 个视频（烧录字幕）` : '生成视频（烧录字幕）' });
  }, '无法开始生成视频');

  return (
    <Card>
      <CardHeader icon={<Film className="size-4" />} title="导出字幕 / 生成视频" help={<HelpButton k="karaoke.output" />}
        description="ASS 字幕可以用在支持 ASS 的播放器和剪辑软件里；生成视频会把字幕烧录进画面（MP4），和极简模式的“生成视频”相同。" />
      <CardBody className="space-y-5">
        <div className="flex flex-wrap items-center gap-3">
          <DownloadButton href={ppath('/export/karaoke-ass?download=1')} before={beforeBurn} variant="outline" icon={<Download className="size-4" />}>
            下载 ASS 字幕
          </DownloadButton>
          <span className="text-xs text-muted">{pic.source === 'video' ? '时间已与原视频对齐（含音轨起点偏移）' : '时间从音频起点开始'}；使用当前结果和已保存的样式</span>
        </div>

        <div className="grid gap-4 rounded-xl border border-line p-4 md:grid-cols-[minmax(0,1fr)_auto]">
          <div className="min-w-0 space-y-1.5 md:col-span-2">
            <div className="text-[13px] font-medium">背景</div>
            <Segmented size="sm" label="背景" value={pic.source !== 'black' ? background : 'black'} onChange={setBackground}
              options={[{ value: 'auto', label: pic.source === 'background' ? (pic.kind === 'video' ? '背景视频' : '背景图片') : '原视频',
                disabled: pic.source === 'black' }, { value: 'black', label: '纯黑' }]} />
            <BackgroundControl pic={pic} />
            {pic.source === 'background' && pic.kind === 'video' && (
              <div className="space-y-1.5 pt-1">
                <div className="flex flex-wrap items-center gap-2">
                  <label className="flex items-center gap-1.5 text-xs text-muted">
                    <input type="checkbox" className="size-4 shrink-0 accent-[var(--color-accent)]"
                      checked={trimBackgroundStart} onChange={(e) => onTrimBackgroundStart(e.target.checked)}
                      aria-label="应用背景视频偏移" />
                    应用偏移 / 拉伸
                  </label>
                  <label htmlFor="background-video-offset" className="text-xs text-muted">偏移量</label>
                  <Input id="background-video-offset" type="number" step="any" value={backgroundOffset}
                    onChange={(e) => onBackgroundOffsetChange(e.target.value)}
                    aria-label="背景视频偏移量" className="w-24" />
                  <Select aria-label="背景视频偏移单位" value={backgroundOffsetUnit}
                    onChange={(e) => onBackgroundOffsetUnitChange(e.target.value as 's' | 'ms')}
                    className="w-20">
                    <option value="s">秒</option>
                    <option value="ms">毫秒</option>
                  </Select>
                  <label htmlFor="background-video-stretch" className="text-xs text-muted">拉伸</label>
                  <Input id="background-video-stretch" type="number" step="0.001" min={0.5} max={2} value={backgroundStretch}
                    onChange={(e) => onBackgroundStretchChange(e.target.value)}
                    aria-label="背景视频拉伸" className="w-24" />
                  <Button size="xs" variant="primary" loading={autoAligningBackground} onClick={autoAlignBackground}
                    icon={<Sparkles className="size-3.5" />}>
                    自动对齐
                  </Button>
                  <Badge tone="ok" title="合成 Live 录像时的推荐用法：先点“自动对齐”，同时得到偏移和拉伸">
                    ★ 推荐 · Live 视频合成
                  </Badge>
                  <Tip content={<span className="block max-w-64">自动对齐比较背景视频音轨与原曲的节奏，算出偏移和拉伸；建议仍可手动微调。拉伸 1 为原速，1.04 表示把快 4% 的 Live 视频拉回歌曲节奏。正数偏移跳过视频开头，负数开头加黑屏。{BACKGROUND_VIDEO_HINT}。</span>}>
                    <button type="button" aria-label="背景视频偏移用法"
                      className="grid size-5 place-items-center rounded-full border border-line-strong text-[11px] font-semibold text-muted hover:border-accent hover:text-accent">?</button>
                  </Tip>
                </div>
                <div className="text-xs text-subtle">Live 视频合成神器：现场录像的速度常与音频不同，只填偏移会越到后面越错开——点“自动对齐”会同时算出偏移和拉伸，让画面跟着音频走。它只读取背景视频音轨做比较，不会把这条音轨混入成片；预览与生成同步应用，不修改原文件。</div>
              </div>
            )}
          </div>
          <div className="min-w-0 space-y-1.5">
            <div className="text-[13px] font-medium">音频</div>
            <MultiToggle<AudioVersion> size="sm" label="音频" value={audios} onChange={setAudios} options={[
              { value: 'original', label: '原唱' },
              { value: 'instrumental', label: '伴唱', disabled: !canMix, title: canMix ? '去掉人声' : noStems },
              { value: 'mix', label: '降低人声', disabled: !canMix, title: canMix ? undefined : noStems },
              { value: 'none', label: '无声' },
            ]} />
            <div className="text-xs text-subtle">可以多选：每种声音各生成一个视频</div>
          </div>
          <div className="min-w-0 space-y-1.5">
            <div className="text-[13px] font-medium">画质</div>
            <Segmented size="sm" label="画质" value={quality} onChange={setQuality} options={[{ value: 'standard', label: '标准（较快）' }, { value: 'high', label: '高' }]} />
          </div>
          <div className="min-w-0 space-y-1.5 md:col-span-2">
            <label className="flex items-center gap-2 text-[13px] font-medium hover:bg-surface-2 rounded-lg px-1.5 py-1 cursor-pointer">
              <input type="checkbox" className="size-4 shrink-0 accent-[var(--color-accent)]" checked={pitch.enabled}
                onChange={(e) => pitchPatch((p) => { p.enabled = e.target.checked; })} aria-label="显示音高曲线和音名" />
              显示音高曲线和音名
            </label>
            <div className="text-xs text-subtle">
              预览和生成的视频都会叠加（ASS 下载不含）。优先分析当前有效的人声分轨；没有时改用原曲并提示。外观（位置、颜色、字号、面板高度等）在右侧「音高显示」面板里调整。
            </div>
          </div>
          {audios.includes('mix') && canMix && (
            <div className="min-w-0 space-y-1.5 md:col-span-2">
              <div className="text-[13px] font-medium">人声保留</div>
              <SliderField name="人声保留" value={vocalPct} onChange={setVocalPct} min={0} max={100} step={1} unit="%"
                trackClassName="min-w-40" />
              <div className="text-xs text-subtle">降低人声时保留多少人声（伴唱是完全去掉人声）；伴奏保持 100%。只用于这里的烧录，不影响“导出”页的混音。</div>
            </div>
          )}
          {(audios.includes('instrumental') || audios.includes('mix')) && canMix && (
            <div className="min-w-0 space-y-1.5 md:col-span-2">
              <label className="flex items-center gap-2 text-[13px] font-medium hover:bg-surface-2 rounded-lg px-1.5 py-1 cursor-pointer">
                <input type="checkbox" className="size-4 shrink-0 accent-[var(--color-accent)]" checked={splice}
                  onChange={(e) => setSplice(e.target.checked)} aria-label="无人声段保留原曲" />
                无人声段保留原曲
              </label>
              <div className="text-xs text-subtle">前奏 / 间奏 / 尾奏（超过 8 秒没有人声的段落）直接使用原曲：二胡等被分离模型连同人声一起削掉的器乐得以保留；人声段仍用消音伴奏。只影响伴唱和降低人声。自动检测按对齐行时间找段落，并用人声分轨复核——仍能听到歌声的段落会跳过并在烧录警告里列出；高音长音容易让对齐提前结束行，把歌声误判成间奏，有贴回原曲人声的风险，生成后请留意警告。</div>
              {splice && (
                <div className="space-y-2 pt-1">
                  <Segmented size="sm" label="拼接方式" value={spliceMode} onChange={setSpliceMode}
                    options={[{ value: 'auto', label: '按歌词自动检测' }, { value: 'manual', label: '手动指定' }]} />
                  {spliceMode === 'manual' && (
                    <div className="space-y-2">
                      {spliceRanges.map((r, i) => (
                        <div key={i} className="flex items-center gap-2">
                          <Input className="w-24 font-mono" placeholder="0:00.000" value={r.start} aria-label="开始"
                            onChange={(e) => setSpliceRanges(spliceRanges.map((x, j) => j === i ? { ...x, start: e.target.value } : x))} />
                          <Tip content="把当前播放位置填入开始">
                            <Button variant="ghost" size="sm" aria-label="开始填入播放位置"
                              onClick={() => setSpliceRanges(spliceRanges.map((x, j) => j === i ? { ...x, start: fmtPlayhead() } : x))}>
                              <Crosshair className="size-4" /></Button>
                          </Tip>
                          <span className="text-subtle">–</span>
                          <Input className="w-24 font-mono" placeholder="0:49.500" value={r.end} aria-label="结束"
                            onChange={(e) => setSpliceRanges(spliceRanges.map((x, j) => j === i ? { ...x, end: e.target.value } : x))} />
                          <Tip content="把当前播放位置填入结束">
                            <Button variant="ghost" size="sm" aria-label="结束填入播放位置"
                              onClick={() => setSpliceRanges(spliceRanges.map((x, j) => j === i ? { ...x, end: fmtPlayhead() } : x))}>
                              <Crosshair className="size-4" /></Button>
                          </Tip>
                          <Button variant="ghost" size="sm" aria-label="删除时间段"
                            onClick={() => setSpliceRanges(spliceRanges.filter((_, j) => j !== i))}><Trash2 className="size-4" /></Button>
                        </div>
                      ))}
                      <div className="flex flex-wrap gap-2">
                        <Button variant="outline" size="sm" onClick={() => setSpliceRanges([...spliceRanges, { start: '', end: '' }])}>添加时间段</Button>
                        <Button variant="outline" size="sm" onClick={fillAutoGaps}>填入自动检测结果</Button>
                      </div>
                      <div className="text-xs text-subtle">这些时间段用原曲，其余全用消音伴唱；一个都不填则全曲消音。格式 m:ss.000（毫秒可选，也接受秒数），点 <Crosshair className="inline size-3" /> 填入当前播放位置。歌词里没有的和声段落自动检测会漏，请在这里补上。</div>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-end gap-3">
          {running && (
            <div className="flex min-w-60 flex-1 items-center gap-3">
              <Progress value={job!.progress ?? 0} className="flex-1" label="生成视频进度" />
              <span className="text-xs text-muted">{job!.message}</span>
            </div>
          )}
          {running && (
            <ConfirmButton size="sm" variant="outline" icon={<X className="size-4" />}
              question="确定取消视频烧录？" confirmLabel="确认取消烧录" keepLabel="继续烧录"
              onConfirm={() => void run(() => cancelJob(job!.id))}>
              取消烧录
            </ConfirmButton>
          )}
          <Button variant="primary" onClick={start} loading={!!running} icon={<Flame className="size-4" />}>一键烧录（生成视频）</Button>
        </div>
        {job?.status === 'failed' && <Callout tone="danger" title="生成视频失败">{job.error ?? job.message}</Callout>}
        {out && (
          <Callout tone="ok" title={videos.length > 1 ? `已生成 ${videos.length} 个视频` : out.filename}
            actions={videos.length === 1 ? <DownloadButton href={out.url} big filename={out.filename} size="sm" variant="primary" icon={<Download className="size-4" />}>下载视频</DownloadButton> : undefined}>
            {out.warnings.length ? out.warnings.join('；') : `生成完成（${fmtRelative(job!.finished ?? job!.created)}）。`}
            {videos.length > 1 && (
              <ul className="mt-2 space-y-1.5">
                {videos.map((v, i) => (
                  <li key={v.filename} className="flex flex-wrap items-center gap-2">
                    <DownloadButton href={v.url} big filename={v.filename} size="xs" variant={i ? 'secondary' : 'primary'}
                      icon={<Download className="size-3.5" />}>下载{v.label}</DownloadButton>
                    <span className="min-w-0 truncate text-xs text-muted">{v.filename}</span>
                  </li>
                ))}
              </ul>
            )}
          </Callout>
        )}
        <p className="text-xs text-subtle">生成视频耗时约为歌曲时长的 0.3–1 倍，可以离开本页，操作在后台继续（右上角可查看进度或取消）；完成后回到这里也能下载。</p>
        <Badge tone="neutral">输出 {pic.width}×{pic.height} · {background === 'black' ? '纯黑背景' : pictureLabel(pic)}</Badge>
      </CardBody>
    </Card>
  );
}

