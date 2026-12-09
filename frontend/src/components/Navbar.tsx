import React from 'react';
import { FolderOpen, LogOut, Plus, Shield } from 'lucide-react';
import type { AuthUser } from '../types';

interface NavbarProps {
  onGoHome?: () => void;
  onOpenSaved?: () => void;
  onOpenAdmin?: () => void;
  onLogout?: () => void;
  currentUser?: AuthUser | null;
  savedCount?: number;
  activeView?: 'home' | 'running' | 'dashboard' | 'admin';
  standalone?: boolean;
  logoSrc?: string;
}

export const Navbar: React.FC<NavbarProps> = ({
  onGoHome,
  onOpenSaved,
  onOpenAdmin,
  onLogout,
  currentUser = null,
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
          <div className="flex items-center gap-2 sm:gap-2.5">
            {currentUser?.role === 'admin' && activeView !== 'admin' && onOpenAdmin && (
              <button
                type="button"
                onClick={onOpenAdmin}
                className="inline-flex items-center gap-1.5 rounded-[5px] border border-[#2b3036] bg-[#2b3036] px-3 py-2 text-[12.5px] font-semibold text-white transition-colors hover:bg-black"
              >
                <Shield className="h-3.5 w-3.5 text-[#ff7a00]" />
                <span>Admin Portal</span>
              </button>
            )}

            {activeView !== 'home' && (!currentUser || currentUser.can_run) && (
              <button
                type="button"
                onClick={onGoHome}
                className="inline-flex items-center gap-1.5 rounded-[5px] border border-[#e5e5e5] bg-white px-3 py-2 text-[12.5px] font-semibold text-[#212121] transition-colors hover:border-[#d36500] hover:bg-[#fff7f2] hover:text-[#d36500]"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>New Analysis</span>
              </button>
            )}

            <button
              type="button"
              onClick={onOpenSaved}
              className="inline-flex items-center gap-2 rounded-[5px] border border-[#e5e5e5] bg-[#f8f8f8] px-3 py-2 text-[12.5px] font-semibold text-[#212121] transition-colors hover:border-[#adbed0] hover:bg-[#f2f3f5]"
            >
              <FolderOpen className="h-3.5 w-3.5 text-[#4a5b6d]" />
              <span className="hidden sm:inline">Saved Reports</span>
              <span className="inline-flex min-w-[20px] items-center justify-center rounded-[3px] bg-[#ff7a00] px-1.5 py-0.5 text-[11px] font-bold text-white">
                {savedCount}
              </span>
            </button>

            {currentUser && (
              <div className="hidden items-center gap-2 rounded-[5px] border border-[#e5e5e5] bg-white px-2.5 py-1.5 md:flex">
                <span className="text-[12px] font-bold text-black">{currentUser.user_id}</span>
                <span
                  className={`rounded-[3px] px-1.5 py-0.5 text-[10px] font-bold uppercase ${
                    currentUser.role === 'admin'
                      ? 'bg-[#2b3036] text-white'
                      : currentUser.role === 'special'
                        ? 'bg-[#fff7f2] text-[#d36500]'
                        : 'bg-[#f2f3f5] text-[#4a5b6d]'
                  }`}
                >
                  {currentUser.role === 'admin'
                    ? 'Admin'
                    : currentUser.role === 'special'
                      ? 'Special'
                      : `${currentUser.runs_used}/${currentUser.run_limit ?? 1}`}
                </span>
              </div>
            )}

            {currentUser && onLogout && (
              <button
                type="button"
                onClick={onLogout}
                title="Sign out"
                className="inline-flex items-center gap-1.5 rounded-[5px] border border-[#e5e5e5] bg-white px-2.5 py-2 text-[12.5px] font-semibold text-[#4a5b6d] transition-colors hover:border-red-200 hover:bg-red-50 hover:text-red-700"
              >
                <LogOut className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">Sign Out</span>
              </button>
            )}
          </div>
        )}
      </div>
    </header>
  );
};
