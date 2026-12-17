import { Download, Moon, Redo2, Sparkles, Sun, Undo2 } from 'lucide-react';
import { cn } from '@/lib/format';
import { HelpButton } from '@/components/guide/Help';
import { ShortcutsButton } from '@/components/guide/Shortcuts';
import { MOD_KEY, SHIFT_KEY } from '@/lib/keys';
import { ppath, setTheme, STEPS, useApp } from '@/store/app';
import { hasActiveTasks, setUi, useSimple } from '@/store/simple';
import { redo, undo } from '@/store/edits';
import { DownloadButton } from '@/components/DownloadButton';
import { Badge, IconButton, Tip } from '@/components/ui';
import { LogIndicator } from './LogPanel';

export function Topbar() {
  const pv = useApp((s) => s.pv);
  const step = useApp((s) => s.step);
  const auxPage = useApp((s) => s.auxPage);
  const nUndo = useApp((s) => s.undo.length);
  const nRedo = useApp((s) => s.redo.length);
  const stepLabel = STEPS.find((s) => s.id === step)?.label;
  const staleCount = pv?.view.results.filter((r) => r.stale).length ?? 0;
  const theme = useApp((s) => s.theme);

  return (
    <header className="sticky top-0 z-10 flex h-14 shrink-0 items-center gap-3 border-b border-line bg-canvas/80 px-4 backdrop-blur-md md:px-6">
      <div className="flex min-w-0 flex-1 items-center gap-2 text-sm whitespace-nowrap">
        {auxPage ? (
          <span className="font-medium">{auxPage === 'tools' ? '工具箱' : '设置'}</span>
        ) : pv ? (
          <>
            <span className="min-w-0 truncate font-medium">{pv.project.name}</span>
            <span className="hidden text-subtle md:inline">/</span>
            <span className="hidden text-muted md:inline">{stepLabel}</span>
            <Badge tone={pv.project.mode === 'lrc' ? 'accent' : 'neutral'} className="ml-1 hidden sm:inline-flex">{pv.project.mode === 'lrc' ? 'LRC 增强' : '普通模式'}</Badge>
            {staleCount > 0 && <Badge className="hidden lg:inline-flex" tone="warn" dot title="改过歌词、读音、校准、模式或换了原曲：这些结果仍可查看，但不再对应现在的输入。到“对齐”重新对齐即可（人工改过的时间会保留）">{staleCount} 个结果已过期</Badge>}
          </>
        ) : (
          <span className="font-medium">项目</span>
        )}
      </div>
      <div className="ml-auto flex shrink-0 items-center gap-1.5">
        {pv && (
          <div className="hidden items-center gap-1 lg:flex">
            <IconButton label={`撤销人工修改的时间（${nUndo}） ${MOD_KEY}+Z`} disabledReason="还没有可撤销的时间修改（只记录人工检查中对单元时间的修改）"
              disabled={!nUndo} onClick={() => void undo()}><Undo2 className="size-4" /></IconButton>
            <IconButton label={`重做（${nRedo}） ${MOD_KEY}+${SHIFT_KEY}+Z`} disabledReason="没有可重做的修改"
              disabled={!nRedo} onClick={() => void redo()}><Redo2 className="size-4" /></IconButton>
            <span className="mx-1 h-5 w-px bg-line" />
          </div>
        )}
        <LogIndicator />
        {pv && (
          <Tip content="下载便携项目包（含音频），可在另一台电脑导入">
            <DownloadButton href={ppath('/package?include_audio=1')} big check={false} size="sm" variant="ghost" aria-label="下载项目包"
              icon={<Download className="size-4" />}><span className="hidden lg:inline">项目包</span></DownloadButton>
          </Tip>
        )}
        {pv && <span className="hidden lg:inline-flex"><ShortcutsButton /></span>}
        <span className="mx-1 h-5 w-px bg-line" />
        {/* same place as the simple mode's “详细模式” switch */}
        <button onClick={() => setUi('simple')} title="切换到极简模式：放入视频和歌词，一键生成卡拉OK视频；任务队列也在那里"
          className="focus-ring flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[13px] font-medium text-muted transition hover:bg-surface-2 hover:text-fg">
          <Sparkles className="size-4 text-accent" /><span className="hidden sm:inline">极简模式</span>
          <QueueCount />
        </button>
        <HelpButton k="ui.modes" />
        <button onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')} aria-label="切换主题" title={theme === 'dark' ? '浅色模式' : '深色模式'}
          className="focus-ring grid size-8 place-items-center rounded-lg text-muted transition hover:bg-surface-2 hover:text-fg">
          {theme === 'dark' ? <Sun className="size-4" /> : <Moon className="size-4" />}
        </button>
      </div>
    </header>
  );
}

/** Simple-mode tasks seen from the detailed mode: how many run, how many wait for the user. */
function QueueCount() {
  const tasks = useSimple((s) => s.tasks);
  const waiting = tasks.filter((t) => t.status === 'waiting').length;
  const busy = hasActiveTasks(tasks) ? tasks.filter((t) => ['preparing', 'queued', 'running'].includes(t.status)).length : 0;
  if (!waiting && !busy) return null;
  return (
    <span className={cn('rounded-full px-1.5 text-[11px] font-semibold tabular-nums',
      waiting ? 'bg-warn-soft text-warn' : 'bg-accent-soft text-accent')}
      title={[busy && `${busy} 个任务进行中`, waiting && `${waiting} 个需要确认开头位置`].filter(Boolean).join('，')}>
      {waiting ? `${waiting} 待确认` : busy}
    </span>
  );
}
