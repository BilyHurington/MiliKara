// Manual unit edits with an undo/redo stack. Every change goes through the
// server (which keeps the model prediction and a history); undo/redo restores
// the exact previous ManualEdit via /restore.
//
// Edits, undo and redo run one after another (a fast ⌘Z ⌘Z never lands out of
// order); a failed undo / redo puts its entry back; entries of a result that
// became stale or was replaced are dropped with a message instead of silently
// changing an old result.

import { api } from '@/lib/api';
import type { AlignmentResult, Issue, LineTiming, ManualEdit, ProjectView, UnitTiming } from '@/lib/types';
import { currentResult, patchResult, resultFrom, run, setPV, toast, useApp, type UndoEntry } from './app';

type SequenceResult = { units: UnitTiming[]; lines: LineTiming[]; issues: Issue[]; low_confidence_unit_ids: string[] };

// Legacy reruns and adoptions could retain a dormant edit, sometimes even locked.
// Undo restores the visible range and lock state without reviving that old time.
function activeManual(u?: UnitTiming): ManualEdit | null {
  if (!u?.manual) return null;
  const m = u.manual;
  if (m.start_ms === u.start_ms && m.end_ms === u.end_ms) return m;
  return m.locked ? { ...m, start_ms: u.start_ms, end_ms: u.end_ms } : null;
}

function applyUnits(pid: string, rid: string, updated: UnitTiming[], sequence?: SequenceResult) {
  const pv = useApp.getState().pv;
  if (!pv || pv.project.id !== pid) return;  // another project was opened meanwhile
  const r = pv.project.results.find((x) => x.id === rid);
  if (!r) return;
  const updatedById = new Map(updated.map((u) => [u.unit_id, u]));
  const low = sequence && new Set(sequence.low_confidence_unit_ids);
  const units = r.units.map((u) => {
    const changed = updatedById.get(u.unit_id);
    if (changed) return changed;
    if (!low || low.has(u.unit_id) === u.flags.includes('low_confidence')) return u;
    return { ...u, flags: low.has(u.unit_id) ? [...u.flags, 'low_confidence'] : u.flags.filter((f) => f !== 'low_confidence') };
  });
  const changedLines = new Set(updated.map((u) => u.line_id));
  const lines = sequence?.lines ?? r.lines.map((l) => {
    if (!changedLines.has(l.line_id)) return l;
    const lineUnits = units.filter((u) => u.line_id === l.line_id);
    const starts = lineUnits.map((u) => u.start_ms).filter((x): x is number => x !== null);
    const ends = lineUnits.map((u) => u.end_ms).filter((x): x is number => x !== null);
    return { ...l, start_ms: starts.length ? Math.min(...starts) : null, end_ms: ends.length ? Math.max(...ends) : null };
  });
  const issues = sequence?.issues ?? r.issues;
  patchResult({ ...r, units, lines, issues } as AlignmentResult);
}

function applyUnit(pid: string, rid: string, ut: UnitTiming) {
  applyUnits(pid, rid, [ut]);
}

function unitOf(rid: string, uid: string): UnitTiming | undefined {
  return useApp.getState().pv?.project.results.find((r) => r.id === rid)?.units.find((u) => u.unit_id === uid);
}

export function push(entry: UndoEntry) {
  useApp.setState((s) => ({ undo: [...s.undo.slice(-199), entry], redo: [] }));
}

// one edit at a time, in the order they were made
let queue: Promise<unknown> = Promise.resolve();
export function serial<T>(fn: () => Promise<T>): Promise<T> {
  const next = queue.then(fn, fn);
  queue = next.catch(() => undefined);
  return next;
}

const upath = (pid: string, rid: string, uid: string, tail = '') => `/api/projects/${pid}/results/${rid}/units/${uid}${tail}`;

async function edit(rid: string | undefined, uid: string, label: (ut: UnitTiming) => string,
  call: (pid: string, rid: string) => Promise<UnitTiming>, errTitle = '修改失败') {
  const pid = useApp.getState().pid;
  if (!rid || !pid) return;
  await serial(() => run(async () => {
    const before = activeManual(unitOf(rid, uid));
    const ut = await call(pid, rid);
    applyUnit(pid, rid, ut);
    if (useApp.getState().pid === pid) push({ rid, uid, before, after: ut.manual, label: label(ut) });
  }, errTitle));
}

/** Set start/end of a unit (locks it). */
export function setUnitTimes(uid: string, start: number | null, end: number | null, rid = currentResult()?.id) {
  return edit(rid, uid, (ut) => `修改 ${ut.reading}`,
    (pid, r) => api.put<UnitTiming>(upath(pid, r, uid), { start_ms: start, end_ms: end, locked: true }));
}

export function setUnitLock(uid: string, locked: boolean, rid = currentResult()?.id) {
  return edit(rid, uid, (ut) => (locked ? `锁定 ${ut.reading}` : `解锁 ${ut.reading}`),
    (pid, r) => api.post<UnitTiming>(upath(pid, r, uid, '/lock'), { locked }), '操作失败');
}

export function clearUnitManual(uid: string, rid = currentResult()?.id) {
  return edit(rid, uid, (ut) => `恢复模型时间 ${ut.reading}`,
    (pid, r) => api.del<UnitTiming>(upath(pid, r, uid, '/manual')), '操作失败');
}

/** Several units moved in one call (a start alone shifts them, a start and end stretch them; every unit
 * locked), undone / redone as one step. */
function retime(rid: string | undefined, unitIds: string[], url: (pid: string, rid: string) => string,
  body: Record<string, unknown>, label: (stretch: boolean, n: number) => string) {
  const pid = useApp.getState().pid;
  if (!rid || !pid || !unitIds.length) return Promise.resolve();
  return serial(() => run(async () => {
    const r = useApp.getState().pv?.project.results.find((x) => x.id === rid);
    const ids = new Set(unitIds);
    const before = new Map((r?.units ?? []).filter((u) => ids.has(u.unit_id)).map((u) => [u.unit_id, activeManual(u)]));
    const res = await api.post<{ units: UnitTiming[] }>(url(pid, rid), body);
    applyUnits(pid, rid, res.units);
    if (useApp.getState().pid !== pid || !res.units.length) return;
    const items = res.units.map((ut) => ({ uid: ut.unit_id, before: before.get(ut.unit_id) ?? null, after: ut.manual }));
    const stretch = !!res.units[0].manual?.note?.endsWith('伸缩');
    push({ rid, uid: items[0].uid, before: items[0].before, after: items[0].after, label: label(stretch, items.length), items });
  }, '调整失败'));
}

/** Align a line's units in sequence and save them as one undoable manual edit. */
export function alignLineSequence(lineId: string, startMs: number, rid = currentResult()?.id) {
  const pid = useApp.getState().pid;
  if (!rid || !pid) return Promise.resolve();
  return serial(() => run(async () => {
    const r = useApp.getState().pv?.project.results.find((x) => x.id === rid);
    const lineUnits = (r?.units ?? []).filter((u) => u.line_id === lineId);
    const before = new Map(lineUnits.map((u) => [u.unit_id, activeManual(u)]));
    const response = await api.post<SequenceResult>(
      `/api/projects/${pid}/results/${rid}/lines/${lineId}/align-sequence`,
      { start_ms: startMs },
    );
    applyUnits(pid, rid, response.units, response);
    if (useApp.getState().pid !== pid || !response.units.length) return;
    const items = response.units.map((u) => ({ uid: u.unit_id, before: before.get(u.unit_id) ?? null, after: u.manual }));
    push({
      rid, uid: items[0].uid, before: items[0].before, after: items[0].after,
      label: '一键对齐整行', items, sequenceLineId: lineId,
    });
  }, '一键对齐失败'));
}

/** Move a whole line: a start alone shifts it, a start and end stretch it (every unit locked); one undo step. */
export function retimeLine(lineId: string, start: number | null, end: number | null, rid = currentResult()?.id) {
  const r = useApp.getState().pv?.project.results.find((x) => x.id === rid);
  const ids = (r?.units ?? []).filter((u) => u.line_id === lineId).map((u) => u.unit_id);
  return retime(rid, ids, (pid, r2) => `/api/projects/${pid}/results/${r2}/lines/${lineId}/retime`,
    { start_ms: start, end_ms: end }, (stretch) => (stretch ? '整行伸缩' : '整行平移'));
}

/** Move the selected units together (the waveform's multi-selection, may span lines); one undo step. */
export function retimeUnits(unitIds: string[], start: number | null, end: number | null, rid = currentResult()?.id) {
  return retime(rid, unitIds, (pid, r2) => `/api/projects/${pid}/results/${r2}/units/retime`,
    { unit_ids: unitIds, start_ms: start, end_ms: end }, (stretch, n) => `${stretch ? '伸缩' : '平移'} ${n} 个单元`);
}

/** Units of these lines were replaced (adopting a rerun / candidate): their undo steps no longer apply. */
export function forgetEdits(rid: string, lineIds: string[]) {
  const lines = new Set(lineIds);
  const r = useApp.getState().pv?.project.results.find((x) => x.id === rid);
  const units = new Set((r?.units ?? []).filter((u) => lines.has(u.line_id)).map((u) => u.unit_id));
  const keep = (e: UndoEntry) => !(e.rid === rid && (units.has(e.uid) || !!e.items?.some((i) => units.has(i.uid))));
  useApp.setState((s) => ({ undo: s.undo.filter(keep), redo: s.redo.filter(keep) }));
}

/** Why an entry cannot be applied any more (null: it can). */
function blocked(e: UndoEntry): string | null {
  if (e.singers) {
    const lines = new Map((useApp.getState().pv?.project.lyrics.lines ?? []).map((l) => [l.id, l.text]));
    const gone = e.singers.before.find((x) => lines.get(x.line_id) !== x.text);
    if (gone) return lines.has(gone.line_id) ? `歌词「${gone.text}」已修改` : '该行歌词已不存在';
    return null;
  }
  const r = resultFrom(useApp.getState().pv, e.rid);
  if (!r) return '该修改所在的对齐结果已不存在';
  if (r.stale) return '该修改所在的对齐结果已过期（输入已修改），不能再改它的时间';
  if (!r.units.some((u) => u.unit_id === e.uid)) return '该单元已不在结果中';
  return null;
}

function step(from: 'undo' | 'redo') {
  return serial(async () => {
    const s = useApp.getState();
    const e = s[from].at(-1);
    const pid = s.pid;
    if (!e || !pid) return;
    const to = from === 'undo' ? 'redo' : 'undo';
    useApp.setState((st) => ({ [from]: st[from].slice(0, -1) }) as any);
    const why = blocked(e);
    if (why) {
      toast('warn', `无法${from === 'undo' ? '撤销' : '重做'}：${e.label}`, `${why}；这一步已从记录中移除`);
      return;
    }
    const items = e.singers ? [] : e.items ?? [{ uid: e.uid, before: e.before, after: e.after }];
    try {
      if (e.singers) {
        const lines = from === 'undo' ? e.singers.before : e.singers.after;
        setPV(await api.put<ProjectView>(`/api/projects/${pid}/singers`, { lines }));
      } else if (e.sequenceLineId) {
        const manuals = Object.fromEntries(items.map((it) => [it.uid, from === 'undo' ? it.before : it.after]));
        const response = await api.post<SequenceResult>(
          `/api/projects/${pid}/results/${e.rid}/lines/${e.sequenceLineId}/restore`, { manuals });
        applyUnits(pid, e.rid, response.units, response);
      } else {
        for (const it of items) {
          const manual: ManualEdit | null = from === 'undo' ? it.before : it.after;
          const ut = await api.post<UnitTiming>(upath(pid, e.rid, it.uid, '/restore'), { manual });
          applyUnit(pid, e.rid, ut);
        }
      }
      if (useApp.getState().pid !== pid) return;
      useApp.setState((st) => ({ [to]: [...st[to], e] }) as any);
      if (e.rid && e.rid !== useApp.getState().resultId) {
        toast('info', `已${from === 'undo' ? '撤销' : '重做'}：${e.label}`, '这一步属于另一个对齐结果', 2500);
      } else {
        toast('info', `已${from === 'undo' ? '撤销' : '重做'}：${e.label}`, undefined, 1800);
      }
    } catch (err: any) {
      // keep the step so it can be tried again
      if (useApp.getState().pid === pid) useApp.setState((st) => ({ [from]: [...st[from], e] }) as any);
      toast('error', `${from === 'undo' ? '撤销' : '重做'}失败`, err?.message ?? String(err));
    }
  });
}

export const undo = () => step('undo');
export const redo = () => step('redo');
