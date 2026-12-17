// Right column: timing summary of the selected line and its unit table.

import { Headphones, Lock, LockOpen, MoveHorizontal, Play, RefreshCw, RotateCcw, Scissors } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { player } from '@/audio/player';
import { revealOnWaveform } from '@/audio/waveformRef';
import { cn, fmtMs, fmtSigned, ROLE_LABEL, STATUS_LABEL } from '@/lib/format';
import type { AlignmentResult, UnitTiming } from '@/lib/types';
import { setPV, toast, useApp, selectUnit, selectedUnitIds } from '@/store/app';
import { alignLineSequence, clearUnitManual, retimeLine, setUnitLock, setUnitTimes } from '@/store/edits';
import { AudioReadingsDialog } from '@/components/AudioReadingsDialog';
import { Badge, Button, IconButton, NumberInput, Table, Td, Th, Tip } from '@/components/ui';
import { flagHelp, flagLabel, unitsRange, type LineStats, type UnitInfo } from './helpers';

const STATUS_TONE = { ok: 'ok', failed: 'danger', unaligned: 'warn', skipped: 'neutral' } as const;

export function playUnit(u: UnitTiming) {
  if (u.start_ms === null || u.end_ms === null) {
    toast('info', '该单元没有时间', u.reason ?? '模型未给出区间；可以手动填写起止时间');
    return;
  }
  useApp.setState({ selUnitId: u.unit_id, selUnitIds: [u.unit_id], selLineId: u.line_id });
  revealOnWaveform(u.start_ms, u.end_ms);
  player.playRange(u.start_ms, u.end_ms, { loop: true, padMs: 150 });
}

export function LineDetail({ stat, result, info, selUnitId, onRerun, onRerunReassign, rerunBusy, contextTexts, onOpenSeparation }: {
  stat: LineStats;
  result: AlignmentResult;
  info: Map<string, UnitInfo>;
  selUnitId: string | null;
  onRerun: () => void;
  onRerunReassign: (start: number, end: number) => void;
  rerunBusy: boolean;
  contextTexts: Map<string, string>;
  onOpenSeparation: () => void;
}) {
  const lt = result.lines.find((l) => l.line_id === stat.line.id);
  const selIds = useApp((s) => s.selUnitIds);  // (a stable array: derived below, not in the selector)
  const multi = selectedUnitIds({ selUnitId, selUnitIds: selIds });
  const editable = !result.stale;
  const [translateLine, setTranslateLine] = useState(false);
  const [sequenceBusy, setSequenceBusy] = useState(false);
  const [audioOpen, setAudioOpen] = useState(false);
  const pid = useApp((s) => s.pid);
  const range = unitsRange(stat.units);
  const tbodyRef = useRef<HTMLTableSectionElement>(null);

  useEffect(() => {
    tbodyRef.current?.querySelector<HTMLElement>(`[data-unit="${selUnitId}"]`)?.scrollIntoView({ block: 'nearest' });
  }, [selUnitId]);

  const playLine = () => {
    if (!range) return toast('info', '该行没有可试听的时间');
    revealOnWaveform(range[0], range[1]);
    player.playRange(range[0], range[1], { loop: true, padMs: 250 });
  };

  const commit = (u: UnitTiming, which: 'start' | 'end', v: number | null) => {
    const start = which === 'start' ? v : u.start_ms;
    const end = which === 'end' ? v : u.end_ms;
    if (start !== null && end !== null && end <= start) {
      toast('error', '结束时间必须晚于开始时间', '区间为 [start, end)');
      return;
    }
    void setUnitTimes(u.unit_id, start, end, result.id);
  };

  const lineStart = range ? range[0] : null;
  const lineEnd = range ? range[1] : null;
  const alignSequence = () => {
    if (lineStart === null) return;
    setSequenceBusy(true);
    void alignLineSequence(stat.line.id, lineStart, result.id).finally(() => setSequenceBusy(false));
  };
  const timedUnits = stat.units.filter((u) => u.start_ms !== null && u.end_ms !== null);
  const firstUnit = timedUnits.reduce<UnitTiming | null>(
    (first, u) => first === null || u.start_ms! < first.start_ms! ? u : first, null,
  );
  const lastUnit = timedUnits.reduce<UnitTiming | null>(
    (last, u) => last === null || u.end_ms! > last.end_ms! ? u : last, null,
  );
  const moveLine = (start: number | null, end: number | null) => {
    if (start === null && end === null) return;
    if (start !== null && start < 0) return toast('error', '时间不能为负');
    if (start !== null && end !== null && end <= start) return toast('error', '行尾必须晚于行首');
    void retimeLine(stat.line.id, start, end, result.id);
  };
  const setBoundary = (which: 'start' | 'end', value: number) => {
    if (value < 0) return toast('error', '时间不能为负');
    const unit = which === 'start' ? firstUnit : lastUnit;
    if (!unit) return toast('error', '该行没有可调整的单元时间');
    let start = which === 'start' ? value : unit.start_ms;
    let end = which === 'end' ? value : unit.end_ms;
    const duration = unit.end_ms! - unit.start_ms!;
    if (which === 'start' && value >= unit.end_ms!) end = value + duration;
    if (which === 'end' && value <= unit.start_ms!) start = Math.max(0, value - duration);
    if (start !== null && end !== null && end <= start) {
      return toast('error', '调整后的单元结束时间必须晚于开始时间');
    }
    void setUnitTimes(unit.unit_id, start, end, result.id);
  };
  const editBoundary = (which: 'start' | 'end', value: number) => {
    if (translateLine && lineStart !== null && lineEnd !== null) {
      const current = which === 'start' ? lineStart : lineEnd;
      const delta = value - current;
      moveLine(lineStart + delta, lineEnd + delta);
    } else {
      setBoundary(which, value);
    }
  };
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1 basis-64">
          <div className="text-[11px] font-medium tracking-[0.08em] text-subtle">第 {stat.index + 1} 行</div>
          <div className="mt-1 text-[17px] leading-6 font-semibold tracking-[-0.01em]">{stat.line.text}</div>
          {stat.line.translation && <div className="mt-0.5 text-[12.5px] text-muted">{stat.line.translation}</div>}
        </div>
        <div className="flex w-full flex-col gap-1.5 sm:w-auto sm:items-start">
          <div className="flex flex-wrap gap-1.5">
            <Button size="sm" variant="secondary" className="flex-1 sm:flex-none" icon={<Play className="size-3.5 fill-current" />} onClick={playLine} disabled={!range}>循环试听整行</Button>
            {pid && (
              <Button size="sm" variant="outline" className="flex-1 sm:flex-none" icon={<Headphones className="size-3.5" />} onClick={() => setAudioOpen(true)}>
                听音识读音
              </Button>
            )}
            <Button size="sm" variant="outline" className="flex-1 sm:flex-none" icon={<Scissors className="size-3.5" />}
              onClick={onOpenSeparation} disabled={!range} disabledReason="该行没有时间，无法二次分离">
              二次分离人声
            </Button>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {result.stale ? (
              <Button size="sm" variant="secondary" className="flex-1 sm:flex-none" icon={<RefreshCw className="size-3.5" />} disabled disabledReason="该结果已过期：请先在“对齐”中重新对齐">局部重跑</Button>
            ) : (
              <>
                <Tip content="只重新对齐本行（及选中的行），生成一个局部结果供对比；不会覆盖当前结果与人工锁定">
                  <Button size="sm" variant="secondary" className="flex-1 sm:flex-none" icon={<RefreshCw className="size-3.5" />} onClick={onRerun} loading={rerunBusy}>局部重跑</Button>
                </Tip>
                <Tip content="把当前行首/行尾作为重跑范围，重新对齐本行所有字；采用结果时会替换本行人工锁定时间">
                  <Button
                    size="sm"
                    variant="outline"
                    className="flex-1 sm:flex-none"
                    icon={<RefreshCw className="size-3.5" />}
                    onClick={() => lineStart !== null && lineEnd !== null && onRerunReassign(lineStart, lineEnd)}
                    loading={rerunBusy}
                    disabled={lineStart === null || lineEnd === null}
                  >
                    按边界重排
                  </Button>
                </Tip>
              </>
            )}
          </div>
        </div>
      </div>

      {lt && (
        <div className="grid grid-cols-2 gap-x-5 gap-y-2.5 rounded-lg border border-line bg-surface-2/40 px-3.5 py-3 text-[12.5px] sm:grid-cols-3">
          <Info label="区间" value={<span className="tabular font-mono">{fmtMs(lt.start_ms)} – {fmtMs(lt.end_ms)}</span>} />
          <Info
            label="锚点"
            value={lt.anchor_ms === null ? '无（普通模式或无时间）' : (
              <span className="tabular font-mono">
                {fmtMs(lt.anchor_ms)} <Badge tone={lt.anchor_kind === 'hard' ? 'ok' : 'neutral'}>{lt.anchor_kind === 'hard' ? '硬' : '软'}</Badge>
              </span>
            )}
          />
          <Info
            label="句首偏差"
            value={lt.anchor_residual_ms === null ? '—' : (
              <span className={cn('tabular font-mono', Math.abs(lt.anchor_residual_ms) > 300 && 'text-warn')}>{fmtSigned(lt.anchor_residual_ms)}</span>
            )}
          />
          <Info label="解码窗口" value={lt.window_ms ? <span className="tabular font-mono">{fmtMs(lt.window_ms[0])} – {fmtMs(lt.window_ms[1])}</span> : '—'} />
          <Info
            label="联合上下文"
            value={lt.context_line_ids.length ? (
              <Tip content={lt.context_line_ids.map((id) => contextTexts.get(id) ?? id).join(' / ')}>
                <span className="cursor-help underline decoration-dotted underline-offset-4">{lt.context_line_ids.length} 行</span>
              </Tip>
            ) : '无'}
          />
          <Info label="音频输入" value={ROLE_LABEL[lt.audio_role ?? ''] ?? lt.audio_role ?? '—'} />
          {lt.candidate && <Info label="已采用" value={<Badge tone="accent">{lt.candidate}</Badge>} />}
          {lt.reason && <Info label="原因" value={<span className="text-danger">{lt.reason}</span>} />}
        </div>
      )}

      {editable && range && (
        <div className="space-y-2 rounded-lg border border-line px-3.5 py-2.5 text-[13px]">
          <div className="flex items-center justify-between gap-3">
            <span className="flex items-center gap-1.5 text-[12px] font-medium text-muted"><MoveHorizontal className="size-3.5" />整行</span>
            <div className="flex items-center gap-3">
              <Tip content="首个单元起点对齐行首，保留各字时长和原有停顿；重叠处改为相接。保存为人工时间，可一次撤销">
                <Button
                  size="xs"
                  variant="outline"
                  onClick={alignSequence}
                  loading={sequenceBusy}
                  disabled={stat.units.some((u) => u.start_ms === null || u.end_ms === null)}
                  disabledReason="请先为本行所有单元补齐有效的开始和结束时间"
                >
                  一键对齐
                </Button>
              </Tip>
              <label className="flex items-center gap-1.5 text-muted">
                <input
                  type="checkbox"
                  className="size-4 accent-[var(--color-accent)]"
                  aria-label="平移"
                  checked={translateLine}
                  onChange={(e) => setTranslateLine(e.target.checked)}
                />
                平移
              </label>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <BoundaryInput label="行首" value={lineStart} onCommit={(v) => editBoundary('start', v)} onCapture={(v) => editBoundary('start', v)} onNudge={(v) => editBoundary('start', v)} />
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <BoundaryInput label="行尾" value={lineEnd} onCommit={(v) => editBoundary('end', v)} onCapture={(v) => editBoundary('end', v)} onNudge={(v) => editBoundary('end', v)} />
          </div>
          <span className="block text-xs text-subtle">
            行首/行尾默认只调整对应边界单元；勾选“平移”后会同步移动整行。输入或取播放头后，离开输入框即保存；播放头超出原区间时，边界单元保留原时长。
            “一键对齐”会将首个单元起点对齐行首，后续单元保留原时长和停顿，并把重叠处改为相接；整行保存为人工时间，可用一次 ⌘Z / Ctrl+Z 撤销。单独的时间修改也可撤销。
          </span>
        </div>
      )}

      {!editable && (
        <div className="rounded-lg bg-warn-soft px-3 py-2 text-xs text-fg/80">
          该结果已过期（输入已修改），只能查看；请重新对齐后再修改时间。
        </div>
      )}

      <Table className="max-h-[460px]">
        <thead>
          <tr>
            <Th className="w-10" />
            <Th>单元</Th>
            <Th>开始 (ms)</Th>
            <Th>结束 (ms)</Th>
            <Th>状态</Th>
            <Th>标记</Th>
            <Th className="text-right">人工</Th>
          </tr>
        </thead>
        <tbody ref={tbodyRef}>
          {stat.units.map((u) => {
            const ui = info.get(u.unit_id);
            const sel = u.unit_id === selUnitId || (multi.length > 1 && multi.includes(u.unit_id));
            const differs = !!u.manual && (u.manual.start_ms !== u.model_start_ms || u.manual.end_ms !== u.model_end_ms);
            return (
              <tr
                key={u.unit_id}
                data-unit={u.unit_id}
                onMouseDown={(e) => { if (e.shiftKey || e.metaKey || e.ctrlKey) e.preventDefault(); }}  // (no text selection)
                onClick={(e) => (e.shiftKey ? selectUnit(u.unit_id, 'range')
                  : e.metaKey || e.ctrlKey ? selectUnit(u.unit_id, 'toggle') : playUnit(u))}
                className={cn('cursor-pointer transition', sel ? 'bg-accent-soft/70' : 'hover:bg-surface-2/70')}
              >
                <Td>
                  <IconButton size="xs" label="循环试听" onClick={(e) => { e.stopPropagation(); playUnit(u); }}>
                    <Play className="size-3 fill-current" />
                  </IconButton>
                </Td>
                <Td>
                  <div className="flex items-baseline gap-1.5 whitespace-nowrap">
                    <span className="text-[15px] font-semibold">{ui?.unitSurface || u.reading}</span>
                    {ui && !ui.unitSurface && (
                      <span className="text-xs text-muted">{ui.segSurface}{ui.count > 1 ? ` ${ui.pos + 1}/${ui.count}` : ''}</span>
                    )}
                    {ui?.unitSurface && ui.unitSurface !== u.reading && <span className="text-xs text-muted">{u.reading}</span>}
                  </div>
                </Td>
                <Td onClick={(e) => e.stopPropagation()}>
                  <NumberInput className="w-28" value={u.start_ms} disabled={!editable} min={0} onCommit={(v) => commit(u, 'start', v)} />
                  {differs && <div className="tabular mt-0.5 font-mono text-[11px] text-subtle" title="模型原始预测">模型 {u.model_start_ms ?? '—'}</div>}
                </Td>
                <Td onClick={(e) => e.stopPropagation()}>
                  <NumberInput className="w-28" value={u.end_ms} disabled={!editable} min={0} onCommit={(v) => commit(u, 'end', v)} />
                  {differs && <div className="tabular mt-0.5 font-mono text-[11px] text-subtle" title="模型原始预测">模型 {u.model_end_ms ?? '—'}</div>}
                  {u.tail && !u.manual && (
                    <Tip content={`尾音修正（${u.tail.method}）：${u.tail.reason}；原值 ${u.tail.original_end_ms ?? '—'}`}>
                      <div className="mt-0.5 cursor-help text-[11px] text-info">尾音已修正</div>
                    </Tip>
                  )}
                </Td>
                <Td>
                  <Badge tone={STATUS_TONE[u.status]}>{STATUS_LABEL[u.status] ?? u.status}</Badge>
                  {u.reason && <div className="mt-1 max-w-48 text-[11px] leading-4 text-danger">{u.reason}</div>}
                </Td>
                <Td>
                  <div className="flex max-w-56 flex-wrap gap-1">
                    {u.flags.map((f) => (
                      <Tip key={f} content={flagHelp(f)}>
                        <span className="cursor-help"><Badge tone={f === 'manual' ? 'ok' : f === 'adopted' ? 'accent' : f === 'held' ? 'neutral' : 'warn'}>{flagLabel(f)}</Badge></span>
                      </Tip>
                    ))}
                  </div>
                </Td>
                <Td className="text-right" onClick={(e) => e.stopPropagation()}>
                  <div className="flex justify-end gap-0.5">
                    <IconButton
                      size="xs"
                      label={u.manual?.locked ? '已锁定：重跑不会覆盖（点击解锁）' : '锁定当前时间'}
                      disabled={!editable || (u.start_ms === null && !u.manual)}
                      onClick={() => void setUnitLock(u.unit_id, !u.manual?.locked, result.id)}
                      className={u.manual?.locked ? 'text-ok' : undefined}
                    >
                      {u.manual?.locked ? <Lock className="size-3.5" /> : <LockOpen className="size-3.5" />}
                    </IconButton>
                    <IconButton
                      size="xs"
                      label="恢复模型时间（保留修改历史）"
                      disabled={!editable || !u.manual}
                      onClick={() => void clearUnitManual(u.unit_id, result.id)}
                    >
                      <RotateCcw className="size-3.5" />
                    </IconButton>
                  </div>
                </Td>
              </tr>
            );
          })}
        </tbody>
      </Table>
      {audioOpen && pid && (
        <AudioReadingsDialog
          projectId={pid}
          title={`第 ${stat.index + 1} 行`}
          initialLineIds={[stat.line.id]}
          onClose={() => setAudioOpen(false)}
          onApplied={(pv) => setPV(pv)}
        />
      )}
    </div>
  );
}

function BoundaryInput({ label, value, onCommit, onCapture, onNudge }: {
  label: string;
  value: number | null;
  onCommit: (value: number) => void;
  onCapture: (value: number) => void;
  onNudge: (value: number) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [hovered, setHovered] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);
  const capturedValue = useRef<number | null>(null);
  const cancelled = useRef(false);

  const commit = (raw: string) => {
    if (cancelled.current) {
      cancelled.current = false;
      capturedValue.current = null;
      setDraft(null);
      return;
    }
    const captured = capturedValue.current;
    capturedValue.current = null;
    setDraft(null);
    const text = raw.trim();
    if (captured === null && !text) return;
    const next = captured ?? Number(text);
    if (!Number.isFinite(next) || next === value) return;
    if (captured !== null) onCapture(next);
    else onCommit(next);
  };

  return (
    <div className="flex items-center gap-1.5 text-muted" onMouseEnter={() => setHovered(true)} onMouseLeave={() => setHovered(false)}>
      <label className="flex items-center gap-1.5" htmlFor={`line-boundary-${label}`}>
        {label}
        <input
          ref={inputRef}
          id={`line-boundary-${label}`}
          aria-label={label}
          className="focus-ring h-8 w-28 rounded-lg border border-line bg-surface px-2 font-mono text-[13px] text-fg tabular transition hover:border-line-strong focus:border-accent"
          type="number"
          inputMode="numeric"
          min={0}
          step={1}
          value={draft ?? (value === null ? '' : String(value))}
          onFocus={() => {
            if (capturedValue.current === null && draft === null) setDraft(value === null ? '' : String(value));
          }}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={(e) => commit(e.currentTarget.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') e.currentTarget.blur();
            if (e.key === 'Escape') {
              cancelled.current = true;
              capturedValue.current = null;
              setDraft(null);
              e.currentTarget.blur();
            }
          }}
        />
      </label>
      <Button
        size="xs"
        variant="secondary"
        disabled={!hovered}
        title="鼠标移入后可取当前播放头时间"
        aria-label={`取播放头：${label}`}
        onMouseDown={(e) => e.preventDefault()}
        onClick={() => {
          const current = Math.max(0, Math.round(player.positionMs()));
          capturedValue.current = current;
          setDraft(String(current));
          inputRef.current?.focus();
        }}
      >
        取播放头
      </Button>
      <span className="flex gap-1">
        {[-100, -10, 10, 100].map((delta) => (
          <Button
            key={delta}
            size="xs"
            variant="secondary"
            className="tabular font-mono"
            aria-label={`${label} ${delta > 0 ? '+' : '−'}${Math.abs(delta)} ms`}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => {
              const raw = inputRef.current?.value ?? '';
              const current = capturedValue.current ?? (raw.trim() ? Number(raw) : value);
              if (current === null || !Number.isFinite(current)) return;
              capturedValue.current = null;
              setDraft(null);
              onNudge(current + delta);
            }}
          >
            {delta > 0 ? '+' : '−'}{Math.abs(delta)} ms
          </Button>
        ))}
      </span>
    </div>
  );
}

function Info({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="text-[11px] font-medium tracking-[0.06em] text-subtle">{label}</div>
      <div className="mt-1 truncate text-[13px] text-fg">{value}</div>
    </div>
  );
}
