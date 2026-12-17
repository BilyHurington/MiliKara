// A path text box with a 浏览 button: the server opens the OS's folder picker
// (a web page cannot see the server's folders) and the picked path goes into
// the box.

import { FolderOpen } from 'lucide-react';
import { useState } from 'react';
import { api } from '@/lib/api';
import { run } from '@/store/app';
import { Button, Input } from '@/components/ui';

export function DirInput({ value, onChange, onBlur, onPicked, placeholder, disabled, ariaLabel }: {
  value: string;
  onChange: (v: string) => void;
  onBlur?: () => void;
  /** called with the picked path after onChange (e.g. to save right away) */
  onPicked?: (v: string) => void;
  placeholder?: string;
  disabled?: boolean;
  ariaLabel?: string;
}) {
  const [busy, setBusy] = useState(false);

  const browse = () => run(async () => {
    setBusy(true);
    try {
      const r = await api.post<{ path: string | null }>('/api/browse/dir');
      if (r.path) {
        onChange(r.path);
        onPicked?.(r.path);
      }
    } finally {
      setBusy(false);
    }
  }, '选择文件夹失败');

  return (
    <div className="flex gap-2">
      <Input className="min-w-0 flex-1" value={value} onChange={(e) => onChange(e.target.value)} onBlur={onBlur}
        placeholder={placeholder} disabled={disabled} aria-label={ariaLabel} />
      <Button variant="secondary" onClick={browse} disabled={disabled || busy}
        icon={<FolderOpen className="size-3.5" />} aria-label="浏览文件夹">
        {busy ? '选择中…' : '浏览'}
      </Button>
    </div>
  );
}
