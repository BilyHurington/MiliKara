// Step 1: plain vs LRC-enhanced mode. Switching keeps inputs and manual edits;
// results that no longer match are marked stale by the server.

import { ArrowRight, Check, Timer, Type } from 'lucide-react';
import { useState } from 'react';
import { api } from '@/lib/api';
import { cn } from '@/lib/format';
import { isEnter, isEscape } from '@/lib/keys';
import type { Mode, ProjectView } from '@/lib/types';
import { loadProjects, ppath, run, setPV, setStep, toast, useProject, useView } from '@/store/app';
import { saveSettings, setUi } from '@/store/simple';
import { arrowNav, Button, Callout, Card, CardBody, CardHeader, Input, PageHeader } from '@/components/ui';
import { INTRO } from '@/lib/guide';
import { HelpButton } from '@/components/guide/Help';

const MODES: { value: Mode; title: string; icon: typeof Type; points: string[] }[] = [
  {
    value: 'plain',
    title: '普通模式',
    icon: Type,
    points: ['音频 + 歌词文字', '只靠声音对齐整首歌', '导入 LRC 时只用文字，会提示时间没有使用'],
  },
  {
    value: 'lrc',
    title: 'LRC 增强模式',
    icon: Timer,
    points: ['音频 + 带行时间的歌词（LRC）', '先标出第一句开始唱的位置', '用每行的时间帮助定位，长前奏、间奏、重复副歌更稳'],
  },
  {
    value: 'separate',
    title: '只分离人声',
    icon: Check,
    points: ['只需要视频，不需要歌词', '自动分离人声，把伴奏合进原视频画面', '不做字幕：适合画面已带卡拉OK字幕、只缺伴奏版的视频'],
  },
];

export function ModeChoice({ value, onChange }: { value: Mode; onChange: (m: Mode) => void }) {
  return (
    <div className="grid gap-3 sm:grid-cols-3" role="radiogroup" aria-label="对齐模式" onKeyDown={(e) => arrowNav(e)}>
      {MODES.map((m) => {
        const Icon = m.icon;
        const on = value === m.value;
        return (
          <button
            key={m.value}
            type="button"
            role="radio"
            aria-checked={on}
            tabIndex={on ? 0 : -1}
            onClick={() => onChange(m.value)}
            className={cn(
              'focus-ring relative rounded-2xl border p-4 text-left transition',
              on ? 'border-accent bg-accent-soft/60 ring-1 ring-accent' : 'border-line hover:border-line-strong hover:bg-surface-2',
            )}
          >
            <div className="flex items-center gap-2.5">
              <div className={cn('grid size-8 place-items-center rounded-lg', on ? 'bg-accent text-accent-fg' : 'bg-surface-2 text-muted')}>
                <Icon className="size-4" />
              </div>
              <span className="font-semibold">{m.title}</span>
              {on && <Check className="ml-auto size-4 text-accent" />}
            </div>
            <ul className="mt-3 space-y-1.5 text-[13px] leading-5 text-muted">
              {m.points.map((p) => (
                <li key={p} className="flex gap-2"><span className="mt-2 size-1 shrink-0 rounded-full bg-current" />{p}</li>
              ))}
            </ul>
          </button>
        );
      })}
    </div>
  );
}

export function ModePage() {
  const project = useProject()!;
  const view = useView()!;
  const [name, setName] = useState(project.name);

  const setMode = (mode: Mode) => {
    if (mode === 'separate') {
      // 只分离人声不是项目模式（没有歌词和对齐）：转到极简模式的同名单步流程
      void run(async () => {
        await saveSettings({ simple: { default_mode: 'separate' } });
        setUi('simple');
        toast('ok', '已切换到极简模式的“只分离人声”', '放入视频即可开始；也可以随时切回详细模式');
      }, '切换失败');
      return;
    }
    if (mode === project.mode) return;
    void run(async () => {
      setPV(await api.patch<ProjectView>(ppath(''), { mode }));
      toast('ok', `已切换到${mode === 'lrc' ? ' LRC 增强' : '普通'}模式`, '输入与人工修改均已保留；不再适用的结果会标记为过期');
    });
  };

  const rename = () => {
    if (name.trim() && name.trim() !== project.name) {
      void run(async () => {
        setPV(await api.patch<ProjectView>(ppath(''), { name: name.trim() }));
        await loadProjects();
      });
    }
  };

  const stale = view.results.filter((r) => r.stale);

  return (
    <>
      <PageHeader
        eyebrow="第 1 步"
        title="选择对齐模式"
        description={INTRO.mode}
        actions={<Button variant="primary" onClick={() => setStep('input')} icon={<ArrowRight className="size-4" />}>下一步：音频与歌词</Button>}
      />
      <div className="space-y-6">
        <Card>
          <CardHeader title="模式" help={<HelpButton k="mode.choice" />} />
          <CardBody className="space-y-4">
            <ModeChoice value={project.mode} onChange={setMode} />
            {view.mode_notice && <Callout tone="warn">{view.mode_notice}</Callout>}
            {stale.length > 0 && (
              <Callout tone="info" title={`${stale.length} 个结果已过期`}>
                {stale[0].stale_reason}。旧结果仍可在“人工检查”中查看，但不再对应当前设置。
              </Callout>
            )}
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="项目名称" />
          <CardBody>
            <Input value={name} aria-label="项目名称" onChange={(e) => setName(e.target.value)} onBlur={rename} className="max-w-md"
              onKeyDown={(e) => {
                if (isEnter(e)) e.currentTarget.blur();  // saved once, on blur
                if (isEscape(e)) setName(project.name);
              }} />
          </CardBody>
        </Card>
      </div>
    </>
  );
}
