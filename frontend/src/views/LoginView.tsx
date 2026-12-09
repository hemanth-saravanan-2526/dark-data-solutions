import React, { useState } from 'react';
import { motion } from 'framer-motion';
import { ArrowRight, Check, Eye, EyeOff, Lock, User } from 'lucide-react';

interface LoginViewProps {
  onLogin: (userId: string, password: string) => Promise<void>;
  submitting: boolean;
  error: string | null;
}

export const LoginView: React.FC<LoginViewProps> = ({
  onLogin,
  submitting,
  error,
}) => {
  const [userId, setUserId] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const uid = userId.trim();
    if (!uid || !password) {
      setLocalError('Please enter both your User ID and Password.');
      return;
    }
    setLocalError(null);
    await onLogin(uid, password);
  };

  const displayError = localError || error;

  return (
    <div className="flex min-h-[calc(100vh-120px)] items-center justify-center bg-[#f8f8f8] px-4 py-12 sm:px-6 lg:px-8">
      <motion.div
        initial={{ opacity: 0, y: 14 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.35 }}
        className="grid w-full max-w-[920px] grid-cols-1 overflow-hidden rounded-[24px] border border-[#e5e5e5] bg-white shadow-[0_18px_48px_rgba(15,23,42,0.07)] lg:grid-cols-12"
      >
        {/* Left Visual Editorial Panel */}
        <div className="relative flex flex-col justify-between overflow-hidden border-b border-[#e5e5e5] bg-gradient-to-br from-[#fffaf5] via-[#fff6ee] to-[#ffffff] p-8 sm:p-10 lg:col-span-6 lg:border-r lg:border-b-0">
          {/* Subtle ambient radial accents */}
          <div
            aria-hidden="true"
            className="pointer-events-none absolute -top-20 -right-20 h-56 w-56 rounded-full bg-[#ff7a00]/10 blur-3xl"
          />

          <div className="relative flex items-center gap-3">
            <img
              src="./mobius-logo.png"
              alt="Mobius Technologies and Services"
              className="h-8 w-auto object-contain"
            />
            <span className="h-5 w-px bg-[#e5e5e5]" />
            <div>
              <p className="text-[13px] font-bold tracking-tight text-black">
                Dark Data Solution
              </p>
              <p className="text-[11px] font-medium text-[#4a5b6d]">
                Catalogue &amp; Search
              </p>
            </div>
          </div>

          <div className="relative my-8">
            <h1 className="font-editorial text-[32px] font-semibold leading-[1.15] tracking-tight text-black sm:text-[36px]">
              Turn buried product facts into{' '}
              <span className="relative inline-block italic text-[#ff7a00]">
                discoverable
                <svg
                  aria-hidden="true"
                  viewBox="0 0 210 14"
                  fill="none"
                  className="pointer-events-none absolute -bottom-1 left-0 h-[9px] w-full"
                  preserveAspectRatio="none"
                >
                  <motion.path
                    d="M3 10.5C58 3.5 142 2.5 207 8.5"
                    stroke="#ff7a00"
                    strokeWidth="3"
                    strokeLinecap="round"
                    strokeDasharray={220}
                    initial={{ strokeDashoffset: 220, opacity: 0 }}
                    animate={{ strokeDashoffset: 0, opacity: 0.9 }}
                    transition={{ duration: 0.65, delay: 0.2, ease: 'easeOut' }}
                  />
                </svg>
              </span>{' '}
              filters.
            </h1>

            <p className="mt-3 text-[13.5px] font-medium text-[#4a5b6d]">
              Every product page already holds the answers.
            </p>
          </div>

          {/* Minimal Visual Dark-Data Transformation Card */}
          <div className="relative rounded-[14px] border border-[#ff7a00]/20 bg-white/90 p-4 shadow-[0_6px_20px_rgba(255,122,0,0.06)] backdrop-blur-sm">
            <div className="flex items-center justify-between text-[11px] font-bold uppercase tracking-[0.08em]">
              <span className="text-[#4a5b6d]">Filterable Coverage</span>
              <span className="text-[#d36500]">18% &rarr; 94%</span>
            </div>

            <div className="mt-2.5 h-2 w-full overflow-hidden rounded-full bg-[#f2f3f5]">
              <motion.div
                initial={{ width: '18%' }}
                animate={{ width: '94%' }}
                transition={{ duration: 1.1, delay: 0.3, ease: 'easeOut' }}
                className="h-full rounded-full bg-gradient-to-r from-[#ff9e44] to-[#ff7a00]"
              />
            </div>

            <div className="mt-3.5 flex flex-wrap gap-1.5">
              {['Waterproof', 'Wide fit', 'Ankle'].map((tag) => (
                <span
                  key={tag}
                  className="inline-flex items-center gap-1 rounded-[4px] border border-[#ff7a00]/20 bg-[#fff7f2] px-2 py-0.5 text-[11px] font-semibold text-[#d36500]"
                >
                  <Check className="h-3 w-3 text-[#ff7a00]" />
                  {tag}
                </span>
              ))}
            </div>
          </div>
        </div>

        {/* Right Sign-In Form */}
        <div className="flex flex-col justify-center bg-white p-8 sm:p-10 lg:col-span-6">
          <h2 className="font-editorial text-[28px] font-semibold text-black">
            Sign in
          </h2>
          <p className="mt-1 text-[13.5px] text-[#4a5b6d]">
            Enter your credentials to continue.
          </p>

          <form onSubmit={handleSubmit} className="mt-6 space-y-4">
            <div>
              <label
                htmlFor="login-user-id"
                className="mb-1.5 block text-[11px] font-bold uppercase tracking-[0.08em] text-[#4a5b6d]"
              >
                User ID
              </label>
              <div className="relative flex items-center">
                <User className="pointer-events-none absolute left-3.5 h-4 w-4 text-[#4a5b6d]" />
                <input
                  id="login-user-id"
                  type="text"
                  autoComplete="username"
                  value={userId}
                  onChange={(e) => setUserId(e.target.value)}
                  disabled={submitting}
                  placeholder="Enter your User ID"
                  className="w-full rounded-[10px] border border-[#d4d4d4] bg-[#fafafa] py-2.5 pl-10 pr-3.5 text-[14px] font-medium text-black placeholder-[#94a3b8] transition-all focus:border-[#ff7a00] focus:bg-white focus:outline-none focus:ring-4 focus:ring-[#ff7a00]/10"
                />
              </div>
            </div>

            <div>
              <label
                htmlFor="login-password"
                className="mb-1.5 block text-[11px] font-bold uppercase tracking-[0.08em] text-[#4a5b6d]"
              >
                Password
              </label>
              <div className="relative flex items-center">
                <Lock className="pointer-events-none absolute left-3.5 h-4 w-4 text-[#4a5b6d]" />
                <input
                  id="login-password"
                  type={showPassword ? 'text' : 'password'}
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  disabled={submitting}
                  placeholder="Enter your password"
                  className="w-full rounded-[10px] border border-[#d4d4d4] bg-[#fafafa] py-2.5 pl-10 pr-10 text-[14px] font-medium text-black placeholder-[#94a3b8] transition-all focus:border-[#ff7a00] focus:bg-white focus:outline-none focus:ring-4 focus:ring-[#ff7a00]/10"
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((prev) => !prev)}
                  className="absolute right-3 rounded p-1 text-[#4a5b6d] hover:text-black"
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                >
                  {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                </button>
              </div>
            </div>

            {displayError && (
              <div className="rounded-[10px] border border-red-200 bg-red-50 px-3.5 py-2.5 text-[13px] font-medium text-red-700">
                {displayError}
              </div>
            )}

            <button
              type="submit"
              disabled={submitting}
              className="mt-2 inline-flex w-full items-center justify-center gap-2 rounded-[10px] bg-[#ff7a00] px-5 py-3 text-[14px] font-bold text-white shadow-[0_4px_14px_rgba(255,122,0,0.3)] transition-all hover:bg-[#e56d00] disabled:cursor-not-allowed disabled:opacity-60"
            >
              {submitting ? (
                <>
                  <span className="h-4 w-4 animate-spin rounded-full border-2 border-white border-t-transparent" />
                  <span>Signing in...</span>
                </>
              ) : (
                <>
                  <span>Sign In</span>
                  <ArrowRight className="h-4 w-4" />
                </>
              )}
            </button>
          </form>
        </div>
      </motion.div>
    </div>
  );
};
