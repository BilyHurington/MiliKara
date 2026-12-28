// Reading editor: every sung line as ruby-style segment chips. Rules never
// overwrite manual / AI / confirmed readings; clicking a chip edits it.

import { Headphones, Languages, Lock, Sparkles, Wand2 } from 'lucide-react';
import { useMemo, useState } from 'react';
import { api } from '@/lib/api';
import { cn, hasLatin, isKanaText, toHiragana, toKatakana } from '@/lib/format';
import type { AlignMode, Line, ProjectView, Segment, SegmentRubyScript, Unit } from '@/lib/types';
import { isSung } from '@/lib/types';
import { ppath, run, setPV, toast, useProject, useView } from '@/store/app';
import { AudioReadingsDialog } from '@/components/AudioReadingsDialog';
import { DeleteLineButton } from '@/components/DeleteLineButton';
import {
  Badge, Button, Callout, Card, CardBody, CardHeader, ConfirmButton, Dialog, EmptyState, Field, Input, Segmented, Select, Switch, Tip,
} from '@/components/ui';
import { HelpButton } from '@/components/guide/Help';
import { WordGroupsDialog } from './WordGroups';

type Filter = 'all' | 'uncertain' | 'manual';

const SOURCE: Record<Segment['reading_source'], { label: string; chip: string; tone: 'accent' | 'ok' | 'info' | 'neutral' }> = {
  manual: { label: '人工', chip: 'border-ok/50 bg-ok-soft', tone: 'ok' },
  ai: { label: 'AI', chip: 'border-accent/40 bg-accent-soft', tone: 'accent' },
  asr: { label: '听音', chip: 'border-info/40 bg-info-soft', tone: 'info' },
  rule: { label: '规则', chip: 'border-line bg-surface-2', tone: 'neutral' },
  import: { label: '导入', chip: 'border-info/40 bg-info-soft', tone: 'info' },
  none: { label: '无', chip: 'border-dashed border-line-strong bg-surface', tone: 'neutral' },
};

const needsCheck = (s: Segment) => s.uncertain && !s.confirmed;

/** The languages a lyric can be sung in; the rules read each of them differently (and the backend
 *  default follows the choice — see `_auto_backend_for`). */
const LANGS: { value: string; label: string }[] = [
  { value: 'ja', label: '日语' },
  { value: 'zh', label: '中文（普通话）' },
  { value: 'yue', label: '粤语（Jyutping）' },
  { value: 'en', label: '英文' },
  { value: 'other', label: '其他' },
];
/** Words (letters, digits) still without a reading: shown as chips too, so they can be given one;
 *  punctuation and spaces stay plain text. */
const readable = (s: Segment) => !s.hidden && (s.units.length > 0 || /[\p{L}\p{N}%％+＋=＝&＆@＠#＃×÷±∞℃°♪♫★♥♡]/u.test(s.surface));
/** A reading unit as the lyrics write it (keeps mixed/katakana such as ちょうカワイイ). */
const shownUnit = (seg: Segment, u: Unit) => u.ruby || (seg.katakana ? toKatakana(u.reading) : u.reading);
const shownReading = (seg: Segment) =>
  seg.units.length
    ? seg.units.map((u) => shownUnit(seg, u)).join('')
    : (seg.katakana && seg.reading ? toKatakana(seg.reading) : (seg.reading ?? ''));
const RUBY_SCRIPT_LABEL: Record<SegmentRubyScript, string> = {
  as_written: '按输入原样',
  hiragana: '平假名',
  katakana: '片假名',
  romaji: '罗马音',
};

export function ReadingsCard() {
  const project = useProject()!;
  const view = useView()!;
  const [filter, setFilter] = useState<Filter>('all');
  const [overwrite, setOverwrite] = useState(true);
  const [busy, setBusy] = useState(false);
  const [lastReport, setLastReport] = useState<{ prepared: string[]; kept: string[]; rederived: string[]; regrouped?: string[]; messages: string[] } | null>(null);
  const [editing, setEditing] = useState<{ line: Line; seg: Segment } | null>(null);
  const [wordLine, setWordLine] = useState<Line | null>(null);
  const [audioOpen, setAudioOpen] = useState(false);
  const hasAudio = !!view.audio.original?.available;

  const lines = useMemo(() => project.lyrics.lines.filter(isSung), [project.lyrics.lines]);
  const counts = useMemo(() => {
    let uncertain = 0;
    let manual = 0;
    for (const l of lines) for (const s of l.segments) {
      if (needsCheck(s)) uncertain += 1;
      if (s.reading_source === 'manual' || s.confirmed) manual += 1;
    }
    return { uncertain, manual };
  }, [lines]);

  const shown = lines.filter((l) => {
    if (filter === 'uncertain') return l.segments.some(needsCheck);
    if (filter === 'manual') return l.segments.some((s) => s.reading_source === 'manual' || s.confirmed);
    return true;
  });

  const prepare = () => run(async () => {    setBusy(true);
    try {
      const pv = await api.post<ProjectView & { report: any }>(ppath('/readings/prepare'), { overwrite_rule: overwrite });
      setPV(pv);
      setLastReport(pv.report);
      const regrouped = pv.report?.regrouped?.length ?? 0;
      toast('ok', '规则注音完成', `填充 ${pv.report?.prepared?.length ?? 0} 行，保留 ${pv.report?.kept?.length ?? 0} 行`
        + (regrouped ? `，${regrouped} 行按词重新分组` : ''));
    } finally {
      setBusy(false);
    }
  }, '规则注音失败');

  const setLanguage = (language: string) => run(async () => {
    setBusy(true);
    try {
      const pv = await api.put<ProjectView & { messages: string[] }>(ppath('/lyrics/language'), { language });
      setPV(pv);
      setLastReport(null);
      toast('ok', '歌词语言已更新', pv.messages?.[0] ?? '规则读音已按新语言重新生成');
    } finally {
      setBusy(false);
    }
  }, '修改歌词语言失败');

  const confirmAll = () => run(async () => {
    const pv = await api.post<ProjectView & { confirmed: number }>(ppath('/readings/confirm-all'), {});
    setPV(pv);
    toast('ok', `已确认 ${pv.confirmed ?? 0} 处待确认读音`, '这些读音已锁定，规则与 AI 不再覆盖');
  }, '一键确认失败');

  return (
    <Card>
      <CardHeader
        icon={<Languages className="size-4" />}
        title="读音与发音单元"
        help={<HelpButton k="enhance.readings" />}
        description="每个词下面是它的读音，切成一拍一拍的发音单元。点词修改；人工、AI 和确认过的读音不会被规则覆盖。"
        actions={
          <>
            <Tip content="关闭时只为还没有读音的片段填充规则读音">
              <span><Switch checked={overwrite} onChange={setOverwrite} label={<span className="text-muted">覆盖旧的规则读音</span>} /></span>
            </Tip>
            <Button variant="soft" size="sm" icon={<Wand2 className="size-4" />} loading={busy} onClick={prepare}>规则注音</Button>
            <Button variant="secondary" size="sm" icon={<Headphones className="size-4" />}
              disabled={!hasAudio || lines.length === 0}
              disabledReason={!hasAudio ? '请先在“音频与歌词”中上传音频' : undefined}
              onClick={() => setAudioOpen(true)}>听音注音</Button>
          </>
        }
      />
      <CardBody className="space-y-4">
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-2 text-xs text-muted">
            歌词语言
            <Select className="h-8 text-xs" value={project.lyrics.language} disabled={busy}
              onChange={(e) => setLanguage(e.target.value)} aria-label="歌词语言">
              {LANGS.map((l) => <option key={l.value} value={l.value}>{l.label}</option>)}
            </Select>
          </label>
          <Segmented<Filter> label="筛选读音"
            size="sm"
            value={filter}
            onChange={setFilter}
            options={[
              { value: 'all', label: `全部 ${lines.length}` },
              { value: 'uncertain', label: `待确认 ${counts.uncertain}` },
              { value: 'manual', label: `人工 ${counts.manual}` },
            ]}
          />
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted">
            {(['manual', 'ai', 'asr', 'rule'] as const).map((k) => <Badge key={k} tone={SOURCE[k].tone}>{SOURCE[k].label}</Badge>)}
            <Badge tone="warn">不确定</Badge>
            <span className="flex items-center gap-1"><Lock className="size-3" />已确认</span>
          </div>
          {counts.uncertain > 0 && (
            <Tip content="把所有「不确定」的读音标记为已确认：读音本身不变，只是锁定，规则与 AI 不再覆盖">
              <span>
                <ConfirmButton size="sm" variant="soft" icon={<Lock className="size-3.5" />}
                  question={`确认全部 ${counts.uncertain} 处待确认读音？确认后规则与 AI 不再覆盖它们。`}
                  confirmLabel="全部确认" keepLabel="先不确认" onConfirm={confirmAll}>
                  一键确认（{counts.uncertain}）
                </ConfirmButton>
              </span>
            </Tip>
          )}
        </div>

        <p className="text-xs leading-5 text-subtle">
          日语按拍整理：拗音合并（きゃ），促音「っ」、拨音「ん」、长音「ー」各自保留为单元。
          中文 / 粤语每个汉字一个单元，读音为不带声调的拼音 / 粤拼；对齐时要么转写成日语拍节送进日语模型（mms-mixed 后端），要么直接用字母送进 MMS_FA（mms-fa 后端，首次使用约 317 MB）。
          单纯改变分组而不改变读音不会改善声学路径；真正的提升来自正确读音。
        </p>

        {view.capability_warnings.map((w) => <Callout key={w} tone="warn">{w}</Callout>)}

        {lastReport && (
          <Callout tone="ok" title="规则注音结果">
            填充 {lastReport.prepared.length} 行 · 保留 {lastReport.kept.length} 行（人工/AI/已确认）
            {lastReport.rederived.length > 0 && ` · ${lastReport.rederived.length} 行因原文变化重新生成，需重新确认`}
            {(lastReport.regrouped?.length ?? 0) > 0 && (
              <div className="text-xs">{lastReport.regrouped!.length} 行的片段已按词重新分组（如 好|き → 好き），读音和发音单元不变</div>
            )}
            {lastReport.messages.slice(0, 3).map((m) => <div key={m} className="text-xs">{m}</div>)}
          </Callout>
        )}

        {lines.length === 0 ? (
          <EmptyState icon={<Languages className="size-5" />} title="还没有参与对齐的歌词" description="请先在“音频与歌词”中导入歌词" />
        ) : shown.length === 0 ? (
          <EmptyState icon={<Sparkles className="size-5" />} title="没有符合筛选的行" description={filter === 'uncertain' ? '所有读音都已确认' : undefined} />
        ) : (
          <ol className="divide-y divide-line overflow-hidden rounded-xl border border-line">
            {shown.map((line) => (
              <LineRow key={line.id} line={line} index={project.lyrics.lines.indexOf(line) + 1} onEdit={(seg) => setEditing({ line, seg })} onWords={() => setWordLine(line)} />
            ))}
          </ol>
        )}
      </CardBody>
      {editing && <EditReadingDialog line={editing.line} seg={editing.seg} onClose={() => setEditing(null)} />}
      {wordLine && <WordGroupsDialog line={wordLine} onClose={() => setWordLine(null)} />}
      {audioOpen && (
        <AudioReadingsDialog
          projectId={project.id}
          title={project.name}
          onClose={() => setAudioOpen(false)}
          onApplied={(pv) => setPV(pv)}
        />
      )}
    </Card>
  );
}

function LineRow({ line, index, onEdit, onWords }: { line: Line; index: number; onEdit: (s: Segment) => void; onWords: () => void }) {
  const noUnits = line.segments.every((s) => !readable(s) && !s.hidden);
  return (
    <li className="group flex gap-4 px-4 py-3 hover:bg-surface-2/40">
      <span className="tabular w-7 shrink-0 pt-2 text-right text-xs text-subtle">{index}</span>
      <div className="min-w-0 flex-1">
        {noUnits ? (
          <div className="pt-1.5 text-sm text-muted">{line.text}<span className="ml-2 text-xs text-warn">（尚无读音，点击“规则注音”）</span></div>
        ) : (
          <div className="flex flex-wrap items-end gap-1.5">
            {line.segments.map((seg) => (seg.hidden
              ? <HiddenBrackets key={seg.id} line={line} seg={seg} />
              : !readable(seg)
              ? <span key={seg.id} className="px-0.5 pb-1 text-sm text-subtle">{seg.surface}</span>
              : <SegmentChip key={seg.id} seg={seg} onClick={() => onEdit(seg)} />))}
          </div>
        )}
        {line.translation && <div className="mt-1.5 text-xs text-subtle">{line.translation}</div>}
      </div>
      <div className="shrink-0 self-start pt-1 opacity-40 transition group-hover:opacity-100 focus-within:opacity-100">
        <Button size="xs" variant="ghost" onClick={onWords}>拆分 / 合并</Button>
        <DeleteLineButton line={line} index={index} />
      </div>
    </li>
  );
}

function SegmentChip({ seg, onClick }: { seg: Segment; onClick: () => void }) {
  const src = SOURCE[seg.reading_source] ?? SOURCE.none;
  const warn = needsCheck(seg);
  const tip = [
    `来源：${src.label}`,
    seg.units.length ? '' : '没有读音：点击填写（不填时这里不参与对齐）',
    seg.katakana ? '注音按歌词的写法显示为片假名' : '',
    seg.ruby_script ? `文字：${RUBY_SCRIPT_LABEL[seg.ruby_script]}` : '',
    seg.ruby_text ? `自定义字幕注音：${seg.ruby_text}` : '',
    seg.align_mode && seg.align_mode !== 'auto' ? `对齐：${seg.align_mode === 'kana' ? '按假名音拍' : '按西文拼写'}` : '',
    seg.show_ruby === true ? '字幕上总是显示注音' : seg.show_ruby === false ? '字幕上不显示注音' : '',
    seg.confirmed ? '已确认' : warn ? '不确定，建议确认' : '',
    seg.note,
    seg.candidates.length ? `候选：${seg.candidates.join(' / ')}` : '',
    seg.lang !== 'ja' ? `语言：${seg.lang}` : '',
  ].filter(Boolean).join(' · ');
  return (
    <Tip content={tip}>
      <button
        onClick={onClick}
        className={cn(
          'focus-ring group relative flex flex-col items-stretch rounded-lg border px-1.5 pt-1 pb-0.5 text-center transition hover:-translate-y-px hover:shadow-sm',
          src.chip,
          warn && 'ring-2 ring-warn/60',
        )}
      >
        <span className="px-0.5 text-[15px] leading-6 font-medium">{seg.surface}</span>
        <span className="flex justify-center divide-x divide-line-strong/60 border-t border-line/70 pt-0.5">
          {seg.units.length ? seg.units.map((u) => (
            <span key={u.id} className="px-1 text-[11px] leading-4 text-muted">{shownUnit(seg, u)}</span>
          )) : seg.reading_source === 'manual' ? <span className="text-xs text-muted">不唱</span> : <span className="px-1 text-[11px] leading-4 font-bold text-warn" aria-label="没有读音">？</span>}
        </span>
        {seg.ruby_text && (
          <span className="border-t border-dashed border-accent/40 px-1 text-[10px] leading-4 font-medium text-accent">
            字幕: {seg.ruby_text}
          </span>
        )}
        {seg.confirmed && <Lock className="absolute -top-1.5 -right-1.5 size-3.5 rounded-full bg-surface p-0.5 text-ok shadow" />}
        {!seg.confirmed && seg.candidates.length > 0 && (
          <span className="absolute -top-1.5 -right-1.5 grid size-3.5 place-items-center rounded-full bg-warn text-[9px] font-bold text-white">{seg.candidates.length}</span>
        )}
      </button>
    </Tip>
  );
}

/** Brackets the AI took for the reading of the word before them: not shown; can be shown again. */
function HiddenBrackets({ line, seg }: { line: Line; seg: Segment }) {
  const show = () => run(async () => {
    setPV(await api.put<ProjectView>(ppath(`/lines/${line.id}/segments/${seg.id}/hidden`), { hidden: false }));
    toast('ok', `「${seg.surface}」会显示在字幕里`, '它没有读音、不参与对齐；是要唱的歌词时，点它补上读音');
  }, '修改失败');
  return (
    <Tip content="括号里是前面那个词的读音（AI 注音判断）：字幕里不显示，也不算演唱">
      <span>
        <ConfirmButton size="xs" variant="ghost" className="mb-0.5 text-subtle line-through" question={`在字幕里显示「${seg.surface}」？`}
          confirmLabel="显示" onConfirm={show}>
          {seg.surface}
        </ConfirmButton>
      </span>
    </Tip>
  );
}

/** Same unit splitting the server applies when units are given: '/' or whitespace. */
function splitUnits(text: string): string[] {
  return text.split(/[\s/／]+/).map((x) => x.trim()).filter(Boolean);
}

function EditReadingDialog({ line, seg, onClose }: { line: Line; seg: Segment; onClose: () => void }) {
  const project = useProject()!;
  const isLatinWord = hasLatin(seg.surface);
  const sign = /^[0-9０-９%％+＋=＝&＆@＠#＃×÷±∞℃°♪♫★♥♡.．]+$/u.test(seg.surface.trim());
  const [silent, setSilent] = useState(sign && !seg.units.length && seg.reading_source === 'manual');
  const [reading, setReading] = useState(shownReading(seg));
  const [units, setUnits] = useState(seg.units.map((u) => shownUnit(seg, u)).join(' / '));
  const [confirm, setConfirm] = useState(true);
  const [ruby, setRuby] = useState<'auto' | 'show' | 'hide'>(seg.show_ruby == null ? 'auto' : seg.show_ruby ? 'show' : 'hide');
  const [rubyScript, setRubyScript] = useState<'auto' | SegmentRubyScript>(seg.ruby_script ?? 'auto');
  const [rubyText, setRubyText] = useState(seg.ruby_text ?? '');
  const [alignMode, setAlignMode] = useState<AlignMode>(seg.align_mode ?? 'auto');
  const [busy, setBusy] = useState(false);
  // 同样的词在别处出现时（同 surface、同语言，西文词兼容 en/ja 互转），可以一并改掉
  const sameMatches = useMemo(() => project.lyrics.lines
    .filter((l) => l.kind === 'lyric' || l.kind === 'harmony')
    .flatMap((l) => l.segments.map((s) => ({ line: l, segment: s })))
    .filter(({ segment: s }) => s.id !== seg.id && !s.hidden && s.surface === seg.surface
      && (isLatinWord ? (s.lang === 'en' || s.lang === 'ja') : s.lang === seg.lang)
      && !s.confirmed && s.reading_source !== 'manual'
      && (!s.reading || toHiragana(s.reading) === toHiragana(seg.reading ?? ''))),
    [project.lyrics.lines, seg, isLatinWord]);
  const sameCount = sameMatches.length;
  const [applySame, setApplySame] = useState(false);
  const unitList = splitUnits(units);
  const joined = unitList.join('');
  const normalized = (v: string) => toHiragana(sign ? v.replace(/\s+/g, '').toLowerCase() : v);
  const mismatch = unitList.length > 0 && reading.trim() !== '' && normalized(joined) !== normalized(reading.trim());
  const kanaReading = isKanaText(reading.trim());

  const pick = (cand: string) => {
    setReading(cand);
    setUnits('');
  };

  // 读音改了，旧的单元切分就不再成立：清空，留空由程序按拍重新拆分（也可以再手填）
  const editReading = (v: string) => {
    setReading(v);
    setUnits('');
  };

  const save = () => run(async () => {
    setBusy(true);
    try {
      const pv = await api.put<ProjectView & { updated_same?: number }>(ppath(`/lines/${line.id}/segments/${seg.id}`), {
        reading: silent ? '' : reading.trim(),
        units: !silent && unitList.length ? unitList : null,
        confirm,
        ruby,
        ruby_script: rubyScript,
        ruby_text: rubyText.trim(),
        align_mode: isLatinWord && kanaReading ? alignMode : undefined,
        apply_same: !silent && applySame && sameCount > 0,
      });
      setPV(pv);
      if (silent) toast('ok', '保留原文，不参与演唱');
      else toast('ok', `已更新「${seg.surface}」`, `${reading.trim()}${confirm ? ' · 已确认' : ''}${applySame && sameCount > 0 ? ` · 另更新 ${pv.updated_same ?? sameCount} 处` : ''}`);
      onClose();
    } finally {
      setBusy(false);
    }
  }, '保存读音失败');

  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={<>修改读音：<span className="text-accent">{seg.surface}</span></>}
      description={<>所在行：{line.text}</>}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>取消</Button>
          <Button variant="primary" loading={busy} disabled={!silent && (!reading.trim() || mismatch)} onClick={save}>保存</Button>
        </>
      }
    >
      <div className="space-y-4">
        {sign && <Switch checked={silent} onChange={setSilent} label="仅显示原文，不参与演唱" />}
        {!silent && <>
        <Field label="读音（用于声学对齐）" hint={sign
          ? '填写实际唱法，如 パーセント、forty five、bai fen zhi si shi wu。空格可分隔西文或拼音单元，保存后重新对齐即可逐个调整时间。'
          : isLatinWord
          ? '西文词可填片假名/平假名（如 マジカ、エトワール）按日语拍对齐，或保留西文原词按西文拼写对齐'
          : seg.lang === 'ja'
            ? '写实际发音，例如助词 は → わ。常用平假名；当て字或特殊唱法写片假名（如 宿敵 → ライバル、ちょうカワイイ），字幕默认照原样显示'
            : `语言：${seg.lang}`}>
          <Input autoFocus value={reading} onChange={(e) => editReading(e.target.value)} className="font-medium" />
        </Field>
        {seg.candidates.length > 0 && (
          <div>
            <div className="mb-1.5 text-[13px] font-medium">候选读音</div>
            <div className="flex flex-wrap gap-1.5">
              {seg.candidates.map((c) => (
                <Button key={c} size="xs" variant={c === reading ? 'soft' : 'secondary'} onClick={() => pick(c)}>{c}</Button>
              ))}
            </div>
          </div>
        )}
        <Field label="发音单元（可选）" hint="用 / 或空格分隔；留空则按拍自动拆分（拗音合并，促音、拨音、长音保留）。修改读音时这里自动清空">
          <Input value={units} onChange={(e) => setUnits(e.target.value)} placeholder="例如 き / み" />
        </Field>
        <div className="rounded-xl bg-surface-2 px-4 py-3">
          <div className="mb-2 text-xs font-medium text-muted">预览</div>
          <div className="flex flex-wrap items-center gap-1.5">
            {unitList.length ? unitList.map((u, i) => (
              <span key={i} className="rounded-md border border-line bg-surface px-2 py-0.5 text-sm">{u}</span>
            )) : <span className="text-xs text-subtle">将由程序按拍拆分</span>}
          </div>
          {mismatch && <div className="mt-2 text-xs text-danger">单元拼起来（{joined}）必须等于读音（{reading.trim()}）</div>}
        </div>
        {isLatinWord && kanaReading && (
          <Field group label="西文对齐方式" hint={{
            auto: '自动：手动填片假名时按日语假名音拍对齐；AI/规则标注的英文词按英文拼写对齐',
            kana: '强制按假名音拍对齐（适合非英语西文或日式片假名唱法）',
            latin: '强制按西文拼写对齐（适合原生英语唱法）',
          }[alignMode]}>
            <Segmented<AlignMode> size="sm" label="西文对齐方式" value={alignMode} onChange={setAlignMode}
              options={[{ value: 'auto', label: '自动' }, { value: 'kana', label: '按假名音拍' }, { value: 'latin', label: '按西文拼写' }]} />
          </Field>
        )}
        <Field group label="字幕注音" hint={{
          auto: '按字幕样式的设置（汉字 / 数字 / 西文 / 假名）',
          show: '这个词总是显示注音（例如给单独某个西文或假名词标读音）',
          hide: '这个词不显示注音',
        }[ruby]}>
          <Segmented size="sm" label="字幕注音" value={ruby} onChange={setRuby}
            options={[{ value: 'auto', label: '自动' }, { value: 'show', label: '显示' }, { value: 'hide', label: '不显示' }]} />
        </Field>
        {ruby !== 'hide' && (
          <>
            <Field group label="注音文字" hint="可只针对这个词单独切换显示文字，实现同一行里平假名、片假名、罗马音混排">
              <Segmented<'auto' | SegmentRubyScript> size="sm" label="注音文字" value={rubyScript} onChange={setRubyScript}
                options={[
                  { value: 'auto', label: '跟随样式' },
                  { value: 'as_written', label: '原样' },
                  { value: 'hiragana', label: '平假名' },
                  { value: 'katakana', label: '片假名' },
                  { value: 'romaji', label: '罗马音' },
                ]} />
            </Field>
            <Field label="自定义字幕注音（可选）" hint="留空则按上方读音与文字规则逐拍显示；填写后会覆盖字幕上显示的注音（例如填 etowāru 或 Magica），不影响对齐时间">
              <Input value={rubyText} onChange={(e) => setRubyText(e.target.value)} placeholder="留空则按读音显示（如 etowāru）" />
            </Field>
          </>
        )}
        <Switch checked={confirm} onChange={setConfirm} label="确认此读音（锁定，规则与 AI 不再覆盖）" />
        {sameCount > 0 && (
          <>
            <Switch checked={applySame} onChange={setApplySame}
              label={`相同的词一起改（还有 ${sameCount} 处「${seg.surface}」）`} />
            {applySame && <div className="rounded-lg bg-surface-2 px-3 py-2 text-xs text-subtle">
              将更新以下 {sameCount} 处同读音的未锁定词{sameMatches.map(({ line: l }, i) => <div key={i}>「{l.text}」</div>)}
            </div>}
          </>
        )}
        <p className="text-xs text-subtle">单元分组改变时会生成新的单元 ID，旧的人工时间不会被误绑到新单元上。</p>
        </>}
      </div>
    </Dialog>
  );
}
