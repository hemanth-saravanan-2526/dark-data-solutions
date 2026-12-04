import React from 'react';
import { FolderOpen, Plus } from 'lucide-react';

interface NavbarProps {
  onGoHome?: () => void;
  onOpenSaved?: () => void;
  savedCount?: number;
  activeView?: 'home' | 'running' | 'dashboard';
  standalone?: boolean;
  logoSrc?: string;
}

export const Navbar: React.FC<NavbarProps> = ({
  onGoHome,
  onOpenSaved,
  savedCount = 0,
  activeView = 'dashboard',
  standalone = false,
  logoSrc = './mobius-logo.png',
}) => {
  const brandInner = (
    <>
      <img
        src={logoSrc}
        alt="Mobius Technologies and Services"
        className="h-8 w-auto object-contain transition-transform duration-200 group-hover:scale-[1.02]"
      />
      <span className="hidden h-6 w-px bg-[#e5e5e5] sm:block" />
      <div className="hidden sm:flex flex-col">
        <span className="text-[13px] font-bold tracking-tight text-black">
          Dark Data Solution
        </span>
        <span className="text-[11px] font-medium text-[#4a5b6d]">
          Catalogue &amp; Search
        </span>
      </div>
    </>
  );

  return (
    <header className="sticky top-0 z-40 h-16 border-b border-[#e5e5e5] bg-white/95 backdrop-blur-sm">
      <div className="mx-auto flex h-full max-w-[1280px] items-center justify-between px-4 sm:px-6 lg:px-8">
        {standalone ? (
          <div className="group flex items-center gap-3 text-left">
            {brandInner}
          </div>
        ) : (
          <button
            type="button"
            onClick={onGoHome}
            className="group flex items-center gap-3 text-left focus:outline-none"
            aria-label="Dark Data Solution Home"
          >
            {brandInner}
          </button>
        )}

        {!standalone && (
          <div className="flex items-center gap-2.5 sm:gap-3">
            {activeView !== 'home' && (
              <button
                type="button"
                onClick={onGoHome}
                className="inline-flex items-center gap-1.5 rounded-[5px] border border-[#e5e5e5] bg-white px-3.5 py-2 text-[13px] font-semibold text-[#212121] transition-colors hover:border-[#d36500] hover:bg-[#fff7f2] hover:text-[#d36500]"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>New Analysis</span>
              </button>
            )}

            <button
              type="button"
              onClick={onOpenSaved}
              className="inline-flex items-center gap-2 rounded-[5px] border border-[#e5e5e5] bg-[#f8f8f8] px-3.5 py-2 text-[13px] font-semibold text-[#212121] transition-colors hover:border-[#adbed0] hover:bg-[#f2f3f5]"
            >
              <FolderOpen className="h-3.5 w-3.5 text-[#4a5b6d]" />
              <span>Saved Reports</span>
              <span className="inline-flex min-w-[20px] items-center justify-center rounded-[3px] bg-[#ff7a00] px-1.5 py-0.5 text-[11px] font-bold text-white">
                {savedCount}
              </span>
            </button>
          </div>
        )}
      </div>
    </header>
  );
};
