// The NCM conversion box: only .ncm files, the options it sends, and the result actions.

import { fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { mockApi, renderUI, seedStore } from '@/test/helpers';
import { useApp } from '@/store/app';
import { AudioCard } from './AudioCard';

const CONVERTED = new Blob([new Uint8Array([1, 2, 3])], { type: 'audio/mpeg' });

function server() {
  return mockApi({
    'POST /api/ncm/convert': () => new Response(CONVERTED, {
      status: 200,
      headers: {
        'Content-Disposition': "attachment; filename*=utf-8''%E6%9F%90%E6%AD%8C%E6%89%8B%20-%20%E6%B5%8B%E8%AF%95.mp3",
        'X-Audio-Duration-Ms': '3000',
        'X-Audio-Sample-Rate': '44100',
        'X-Audio-Channels': '2',
      },
    }),
    'POST /api/projects/proj/audio': () => seedPV,
  });
}

let seedPV: ReturnType<typeof seedStore>;

beforeEach(() => {
  seedPV = seedStore('input');
});

describe('NcmConvertCard', () => {
  it('refuses files that are not .ncm', async () => {
    const api = server();
    const { container } = renderUI(<AudioCard />);
    const input = container.querySelector('input[accept=".ncm"]')!;
    fireEvent.change(input, { target: { files: [new File(['x'], 'song.mp3', { type: 'audio/mpeg' })] } });
    expect(useApp.getState().toasts.at(-1)).toMatchObject({ kind: 'error', title: '不是 NCM 文件' });
    expect(api.find('POST', '/api/ncm/convert')).toHaveLength(0);
  });

  it('converts with the chosen options and can use the result as 原曲', async () => {
    const api = server();
    const { container } = renderUI(<AudioCard />);
    const input = container.querySelector('input[accept=".ncm"]') as HTMLInputElement;

    await userEvent.selectOptions(screen.getByLabelText('输出格式'), 'm4a');
    await userEvent.selectOptions(screen.getByLabelText('比特率'), '192');
    await userEvent.selectOptions(screen.getByLabelText('采样率'), '48000');
    await userEvent.selectOptions(screen.getByLabelText('声道'), '1');
    fireEvent.change(input, { target: { files: [new File(['ncm'], 'song.ncm')] } });
    await userEvent.click(screen.getByRole('button', { name: '转换 NCM' }));

    await waitFor(() => expect(api.find('POST', '/api/ncm/convert')).toHaveLength(1));
    const body = api.find('POST', '/api/ncm/convert')[0].body as FormData;
    expect([body.get('format'), body.get('bitrate'), body.get('sample_rate'), body.get('channels')])
      .toEqual(['m4a', '192', '48000', '1']);
    expect(screen.getByText('某歌手 - 测试.mp3')).toBeInTheDocument();
    expect(screen.getByText('0:03.000')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '设为原曲' }));
    await waitFor(() => expect(api.find('POST', '/api/projects/proj/audio')).toHaveLength(1));
    const upload = api.find('POST', '/api/projects/proj/audio')[0].body as FormData;
    expect(upload.get('role')).toBe('original');
    expect((upload.get('file') as File).name).toBe('某歌手 - 测试.mp3');
  });

  it('does not ask for a bitrate on lossless formats', async () => {
    server();
    renderUI(<AudioCard />);
    expect(screen.getByLabelText('比特率')).toBeEnabled();
    await userEvent.selectOptions(screen.getByLabelText('输出格式'), 'flac');
    expect(screen.getByLabelText('比特率')).toBeDisabled();
  });
});
