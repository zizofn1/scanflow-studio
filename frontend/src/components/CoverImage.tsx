import { useState } from 'react';
import { BookOpen } from 'lucide-react';

interface CoverImageProps {
  src?: string;
  alt: string;
  className?: string;
  fallbackTitle?: string;
}

export function isCoverFailed(src: string | undefined, failedSrc: string | null): boolean {
  return !src || failedSrc === src;
}

export function CoverImage({ src, alt, className = '', fallbackTitle }: CoverImageProps) {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const failed = isCoverFailed(src, failedSrc);

  if (failed) {
    return (
      <div
        className={`flex flex-col items-center justify-center bg-gradient-to-br from-slate-200 via-slate-100 to-indigo-100 dark:from-[#171c2b] dark:via-[#121624] dark:to-[#1d1c34] p-4 text-center ${className}`}
      >
        <BookOpen className="h-8 w-8 text-indigo-500/70 dark:text-indigo-400/60 mb-2" aria-hidden="true" />
        <span className="text-xs font-semibold text-slate-700 dark:text-slate-300 line-clamp-3">
          {fallbackTitle || alt}
        </span>
      </div>
    );
  }

  return (
    <img
      src={src}
      alt={alt}
      referrerPolicy="no-referrer"
      onError={() => setFailedSrc(src ?? null)}
      className={className}
      loading="lazy"
      decoding="async"
    />
  );
}
