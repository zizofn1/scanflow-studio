import { describe, expect, it } from 'vitest';
import {
  getCaptureThumbUrl,
  getChapterExportUrl,
  getSeriesExportUrl,
} from './captures';
import { API_BASE } from './http';

describe('Batch G1 capture export and thumbnail URL helpers', () => {
  it('builds single-chapter export URLs', () => {
    const url = getChapterExportUrl('my ch 1', 'cbz', 'translated');
    expect(url).toBe(
      `${API_BASE}/api/captures/my%20ch%201/export?format=cbz&mode=translated`
    );

    const pdfUrl = getChapterExportUrl('my_ch_1', 'pdf', 'raw');
    expect(pdfUrl).toBe(
      `${API_BASE}/api/captures/my_ch_1/export?format=pdf&mode=raw`
    );
  });

  it('builds series export URLs with default ascending order', () => {
    const url = getSeriesExportUrl({
      folders: ['ch_1', 'ch_2'],
      series: 'Solo Leveling',
      format: 'cbz',
      mode: 'translated',
    });
    expect(url).toContain(`${API_BASE}/api/series/export?`);
    expect(url).toContain('folders=ch_1%2Cch_2');
    expect(url).toContain('series=Solo+Leveling');
    expect(url).toContain('format=cbz');
    expect(url).toContain('mode=translated');
    expect(url).toContain('order=asc');
  });

  it('rewrites local capture URLs to cached thumb URLs and clamps width', () => {
    expect(getCaptureThumbUrl('/captures/ch_1/cover.png', 360)).toBe(
      `${API_BASE}/captures/ch_1/thumb?w=360&subpath=cover.png`
    );
    expect(
      getCaptureThumbUrl(`${API_BASE}/captures/ch_1/translated/001_ar.webp?t=123`, 20)
    ).toBe(
      `${API_BASE}/captures/ch_1/thumb?w=64&subpath=translated%2F001_ar.webp&t=123`
    );
    expect(getCaptureThumbUrl('/captures/ch_1/001.png', 5000)).toBe(
      `${API_BASE}/captures/ch_1/thumb?w=1200&subpath=001.png`
    );
  });

  it('preserves proxy-img, series-cover, external, and data URLs untouched', () => {
    const proxyUrl = `${API_BASE}/proxy-img?url=https%3A%2F%2Fcdn.test%2Fa.jpg`;
    const seriesCoverUrl = `${API_BASE}/api/library/series-cover/abc.jpg`;
    const externalUrl = 'https://cdn.example.com/cover.jpg';
    const dataUrl = 'data:image/png;base64,iVBORw0KGgo=';

    expect(getCaptureThumbUrl(proxyUrl, 360)).toBe(proxyUrl);
    expect(getCaptureThumbUrl(seriesCoverUrl, 360)).toBe(seriesCoverUrl);
    expect(getCaptureThumbUrl(externalUrl, 360)).toBe(externalUrl);
    expect(getCaptureThumbUrl(dataUrl, 360)).toBe(dataUrl);
    expect(getCaptureThumbUrl(undefined, 360)).toBe('');
  });
});
