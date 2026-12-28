import { useState } from 'react';
import { toHiragana, toKatakana } from '@/lib/format';
import { api } from '@/lib/api';
import type { Line, ProjectView, Segment } from '@/lib/types';
import { ppath, run, setPV, toast } from '@/store/app';
import { Button, Dialog, Input } from '@/components/ui';

type Word = { surface: string; reading: string; units: string[] | null; lang: string };
const kanji = /[\p{Script=Han}]/u;
const displayUnits = (s: Segment) => s.units.map((u) => u.ruby || (s.katakana ? toKatakana(u.reading) : u.reading));
const fromSegments = (segments: Segment[]): Word[] => segments.map((s) => ({
  surface: s.surface, reading: displayUnits(s).join('') || s.reading || '',
  units: s.units.length ? displayUnits(s) : null, lang: s.lang,
}));

export function WordGroupsDialog({ line, onClose }: { line: Line; onClose: () => void }) {
  const [snapshot, setSnapshot] = useState<Segment[]>(line.segments);
  const [words, setWords] = useState<Word[]>(() => fromSegments(line.segments));
  const [undo, setUndo] = useState<Segment[] | null>(null);
  const [busy, setBusy] = useState(false);
  const change = (next: Word[]) => { setWords(next); setUndo(null); };
  const update = (index: number, patch: Partial<Word>) => change(words.map((w, i) => i === index ? { ...w, ...patch } : w));
  const split = (index: number, at: number) => {
    const w = words[index];
    const chars = Array.from(w.surface);
    change([...words.slice(0, index),
      { ...w, surface: chars.slice(0, at).join(''), reading: '', units: null },
      { ...w, surface: chars.slice(at).join(''), reading: '', units: null },
      ...words.slice(index + 1)]);
  };
  const merge = (index: number) => {
    const left = words[index - 1], right = words[index];
    change([...words.slice(0, index - 1), {
      ...left, surface: left.surface + right.surface, reading: left.reading + right.reading,
      units: left.units && right.units ? [...left.units, ...right.units] : null,
    }, ...words.slice(index + 1)]);
  };
  const splitKanji = (index: number) => {
    const w = words[index], chars = Array.from(w.surface);
    if (chars.length < 2) return;
    change([...words.slice(0, index), ...chars.map((surface) => ({ ...w, surface, reading: '', units: null })), ...words.slice(index + 1)]);
  };
  let oldOffset = 0;
  const unchangedBlank = new Set<string>();
  for (const seg of snapshot) {
    const end = oldOffset + Array.from(seg.surface).length;
    if (!seg.reading) unchangedBlank.add(`${oldOffset}:${end}`);
    oldOffset = end;
  }
  let wordOffset = 0;
  const valid = words.every((w) => {
    const end = wordOffset + Array.from(w.surface).length;
    const allowedBlank = unchangedBlank.has(`${wordOffset}:${end}`) || !/[\p{L}\p{N}]/u.test(w.surface);
    wordOffset = end;
    return w.surface && (w.reading.trim() || allowedBlank) && (!w.units || toHiragana(w.units.join('')) === toHiragana(w.reading));
  })
    && words.map((w) => w.surface).join('') === line.text;
  const save = () => run(async () => {
    setBusy(true);
    try {
      const pv = await api.put<ProjectView>(ppath(`/lines/${line.id}/words`), { expected: snapshot, words });
      const current = pv.project.lyrics.lines.find((l) => l.id === line.id)?.segments;
      if (current) { setUndo(snapshot); setSnapshot(current); setWords(fromSegments(current)); }
      setPV(pv);
      toast('ok', '词组与逐字读音已保存');
    } finally { setBusy(false); }
  }, '保存词组失败');
  const restore = () => run(async () => {
    if (!undo) return;
    setBusy(true);
    try {
      const pv = await api.put<ProjectView>(ppath(`/lines/${line.id}/words/restore`), { expected: snapshot, restore: undo });
      setPV(pv);
      setSnapshot(undo);
      setWords(fromSegments(undo));
      setUndo(null);
      toast('ok', '已撤销词组修改');
    } finally { setBusy(false); }
  }, '撤销词组失败');
  return <Dialog open onOpenChange={(open) => !open && onClose()} title="调整词组与逐字读音"
    description={`所在行：${line.text}`}
    footer={<><Button variant="ghost" onClick={onClose}>关闭</Button>{undo && <Button variant="secondary" loading={busy} onClick={restore}>撤销上次保存</Button>}<Button variant="primary" loading={busy} disabled={!valid} onClick={save}>保存整行</Button></>}>
    <div className="space-y-3">
      <p className="text-xs text-subtle">点字间的竖线拆分，或合并相邻词组。逐字填写假名，发音单元不变时沿用原时间。改动发音后需要重新对齐。</p>
      <div className="flex flex-wrap gap-2 rounded-lg bg-surface-2 px-3 py-2" aria-label="词组效果">
        {words.map((word, i) => <span key={i} className="flex flex-col items-center">
          <span className="text-xs text-accent">{word.reading || '　'}</span>
          <span className="whitespace-pre">{word.surface}</span>
        </span>)}
      </div>
      {words.map((word, index) => <div key={index} className="rounded-lg border border-line p-3">
        <div className="mb-2 flex flex-wrap items-center gap-1">
          {index > 0 && <Button size="xs" variant="secondary" onClick={() => merge(index)}>与前词合并</Button>}
          {Array.from(word.surface).map((char, at) => <span key={at} className="inline-flex items-center">
            {at > 0 && <button type="button" aria-label={`在「${word.surface}」第 ${at} 字后拆分`}
              className="mx-0.5 rounded px-1 text-accent hover:bg-accent-soft" onClick={() => split(index, at)}>│</button>}
            <span className="text-lg font-medium">{char}</span>
          </span>)}
          {Array.from(word.surface).every((c) => kanji.test(c)) && Array.from(word.surface).length > 1 &&
            <Button size="xs" variant="soft" onClick={() => splitKanji(index)}>汉字逐字拆分</Button>}
        </div>
        <label className="block text-xs text-muted">「{word.surface}」的读音
          <Input className="mt-1" value={word.reading} onChange={(e) => update(index, { reading: e.target.value, units: null })} aria-label={`「${word.surface}」的读音`} />
        </label>
        <label className="mt-2 block text-xs text-muted">发音单元（可选，以 / 分隔）
          <Input className="mt-1" value={word.units?.join(' / ') || ''} onChange={(e) => update(index, { units: e.target.value.trim() ? e.target.value.split(/[\/／]/).map((u) => u.trim()) : null })} aria-label={`「${word.surface}」的发音单元`} />
        </label>
      </div>)}
      {!valid && <p className="text-xs text-danger">词组必须拼回原文；新拆分的字词需填写读音，发音单元必须拼成读音。</p>}
    </div>
  </Dialog>;
}
