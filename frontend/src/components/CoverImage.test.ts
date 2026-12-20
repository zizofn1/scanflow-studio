import { describe, expect, it } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { CoverImage, isCoverFailed } from './CoverImage';

describe('CoverImage', () => {
  it('treats missing src as failed and resets immediately when src changes', () => {
    expect(isCoverFailed(undefined, null)).toBe(true);
    expect(isCoverFailed('', null)).toBe(true);
    expect(isCoverFailed('/old-cover.jpg', '/old-cover.jpg')).toBe(true);
    expect(isCoverFailed('/hd-cover.jpg', '/old-cover.jpg')).toBe(false);
    expect(isCoverFailed('/hd-cover.jpg', null)).toBe(false);
  });

  it('renders fallback markup when src is missing and async img when src is provided', () => {
    const fallbackHtml = renderToStaticMarkup(
      createElement(CoverImage, { src: '', alt: 'Demo Series', fallbackTitle: 'Demo Title' })
    );
    expect(fallbackHtml).toContain('Demo Title');
    expect(fallbackHtml).not.toContain('<img');

    const imgHtml = renderToStaticMarkup(
      createElement(CoverImage, { src: '/hd-cover.jpg', alt: 'Demo Series' })
    );
    expect(imgHtml).toContain('<img');
    expect(imgHtml).toContain('src="/hd-cover.jpg"');
    expect(imgHtml).toContain('decoding="async"');
  });
});
