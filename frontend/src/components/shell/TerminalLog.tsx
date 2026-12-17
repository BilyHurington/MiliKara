// The service's own console output: the same lines the `milikara serve` terminal shows
// (startup, one line per job stage, warnings and tracebacks).  Polled while the panel is open.

import { Copy, Eraser, Pause, Play } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { Button, Tip } from '@/components/ui';
import { api } from '@/lib/api';
import { toast } from '@/store/app';

interface LogLine { n: number; text: string }
interface LogPage { lines: LogLine[]; next: number; earliest: number; missed: boolean }

const MAX_SHOWN = 3000;  // the panel's own cap: the server keeps the last 4000
const POLL_MS = 1000;

export function TerminalLog() {
  const [lines, setLines] = useState<LogLine[]>([]);
  const [follow, setFollow] = useState(true);
  const [gap, setGap] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const since = useRef<number | null>(null);  // null: the first read takes the newest lines
  const followRef = useRef(true);
  const box = useRef<HTMLPreElement>(null);

  followRef.current = follow;

  useEffect(() => {
    let stop = false;
    const load = async () => {
      try {
        const query = since.current === null ? '?limit=600' : `?since=${since.current}&limit=800`;
        const page = await api.get<LogPage>(`/api/logs${query}`);
        if (stop) return;
        since.current = page.next;
        if (page.missed) setGap(true);
        if (page.lines.length) {
          setLines((old) => {
            const all = old.concat(page.lines);
            return all.length > MAX_SHOWN ? all.slice(all.length - MAX_SHOWN) : all;
          });
        }
        setError(null);
      } catch (e: any) {
        if (!stop) setError(e?.message ?? String(e));
      }
    };
    void load();
    const timer = setInterval(() => { if (!document.hidden) void load(); }, POLL_MS);
    return () => { stop = true; clearInterval(timer); };
  }, []);

  useEffect(() => {
    const el = box.current;
    if (el && followRef.current) el.scrollTop = el.scrollHeight;
  }, [lines]);

  const onScroll = () => {
    const el = box.current;
    if (!el) return;
    setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 24);
  };

  const resume = () => {
    setFollow(true);
    const el = box.current;
    if (el) el.scrollTop = el.scrollHeight;
  };

  const copy = () => {
    const text = lines.map((l) => l.text).join('\n');
    if (!navigator.clipboard) {
      toast('error', '复制失败', '浏览器不允许访问剪贴板');
      return;
    }
    void navigator.clipboard.writeText(text).then(
      () => toast('ok', '已复制终端日志', `共 ${lines.length} 行`),
      () => toast('error', '复制失败', '浏览器不允许访问剪贴板'),
    );
  };

  return (
    <div className="flex h-full min-h-0 w-full min-w-0 flex-col gap-2">
      <div className="flex flex-wrap items-center gap-1.5 px-1">
        <span className="text-[11px] text-subtle">与运行 milikara serve 的终端相同</span>
        <div className="ml-auto flex items-center gap-1">
          <Tip content="打开时自动滚动到最新一行；向上翻看时暂停，回到底部后继续">
            <Button size="xs" variant={follow ? 'secondary' : 'ghost'}
              icon={follow ? <Pause className="size-3.5" /> : <Play className="size-3.5" />}
              onClick={() => (follow ? setFollow(false) : resume())}>
              {follow ? '自动滚动' : '已暂停'}
            </Button>
          </Tip>
          <Button size="xs" variant="ghost" icon={<Copy className="size-3.5" />} onClick={copy} disabled={!lines.length}>复制</Button>
          <Button size="xs" variant="ghost" icon={<Eraser className="size-3.5" />}
            onClick={() => { setLines([]); setGap(false); }} disabled={!lines.length}>清空显示</Button>
        </div>
      </div>
      <pre ref={box} onScroll={onScroll} aria-label="终端日志"
        className="min-h-0 flex-1 overflow-auto rounded-lg border border-line bg-canvas p-2 font-mono text-[11px] leading-[1.45] whitespace-pre-wrap break-words">
        {gap && <span className="text-subtle">{'… 更早的日志已不在缓冲区里 …\n'}</span>}
        {lines.map((l) => <div key={l.n}>{l.text || '\u00A0'}</div>)}
        {!lines.length && !error && (
          <span className="text-subtle">还没有输出。服务启动、任务的开始 / 阶段 / 结束、警告和错误都会出现在这里。</span>
        )}
        {error && <span className="text-danger">{`读取日志失败：${error}`}</span>}
      </pre>
      <div className="px-1 text-[11px] leading-4 text-subtle">
        最多保留最近 4000 行；这里只显示，不影响服务运行。“清空显示”只清空这个面板。
      </div>
    </div>
  );
}
