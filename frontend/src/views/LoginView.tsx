import React, { useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import {
  ArrowRight,
  Check,
  Eye,
  EyeOff,
  Globe,
  Lock,
  Mail,
  MailCheck,
  Sparkles,
  User,
} from 'lucide-react';
import type { SignupPayload, SignupResponse } from '../types';

type AuthTabMode = 'signin' | 'signup';

interface LoginViewProps {
  onLogin: (userId: string, password: string) => Promise<void>;
  onSignup?: (payload: SignupPayload) => Promise<SignupResponse>;
  selfSignupEnabled?: boolean;
  submitting: boolean;
  error: string | null;
}

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export const LoginView: React.FC<LoginViewProps> = ({
  onLogin,
  onSignup,
  selfSignupEnabled = true,
  submitting,
  error,
}) => {
  const [mode, setMode] = useState<AuthTabMode>('signin');

  // Sign-In state
  const [userId, setUserId] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);

  // Sign-Up state
  const [fullName, setFullName] = useState('');
  const [email, setEmail] = useState('');
  const [companyWebsite, setCompanyWebsite] = useState('');
  const [websiteConfirm, setWebsiteConfirm] = useState('');
  const [signupSubmitting, setSignupSubmitting] = useState(false);
  const [signupError, setSignupError] = useState<string | null>(null);
  const [signupSuccessEmail, setSignupSuccessEmail] = useState<string | null>(null);

  const canSignUp = Boolean(selfSignupEnabled && onSignup);

  const switchMode = (nextMode: AuthTabMode) => {
    if (submitting || signupSubmitting) return;
    setMode(nextMode);
    setLocalError(null);
    setSignupError(null);
    if (nextMode === 'signin') {
      setSignupSuccessEmail(null);
    }
  };

  const handleSignInSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const uid = userId.trim();
    if (!uid || !password) {
      setLocalError('Please enter both your User ID and Password.');
      return;
    }
    setLocalError(null);
    await onLogin(uid, password);
  };

  const handleSignUpSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!onSignup) return;

    const cleanName = fullName.trim();
    const cleanEmail = email.trim();
    const cleanWebsite = companyWebsite.trim();

    if (cleanName.length < 2) {
      setSignupError('Please enter your full name.');
      return;
    }
    if (!EMAIL_PATTERN.test(cleanEmail)) {
      setSignupError('Please enter a valid work email address.');
      return;
    }
    if (!cleanWebsite || !cleanWebsite.includes('.')) {
      setSignupError('Please enter a valid company website (e.g. https://company.com).');
      return;
    }

    setSignupSubmitting(true);
    setSignupError(null);
    try {
      const res = await onSignup({
        full_name: cleanName,
        email: cleanEmail,
        company_website: cleanWebsite,
        website_confirm: websiteConfirm,
      });
      setSignupSuccessEmail(res.email || cleanEmail);
      setFullName('');
      setEmail('');
      setCompanyWebsite('');
      setWebsiteConfirm('');
    } catch (err) {
      setSignupError(err instanceof Error ? err.message : 'Unable to complete sign-up.');
    } finally {
      setSignupSubmitting(false);
    }
  };

  const handleBackToSignIn = () => {
    setSignupSuccessEmail(null);
    setSignupError(null);
    setMode('signin');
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

        {/* Right Sign-In / Sign-Up Panel */}
        <div className="flex flex-col justify-center bg-white p-8 sm:p-10 lg:col-span-6">
          {canSignUp && !signupSuccessEmail && (
            <div
              role="tablist"
              aria-label="Authentication mode"
              className="mb-6 inline-grid w-full grid-cols-2 rounded-[12px] border border-[#e5e5e5] bg-[#f4f4f5] p-1"
            >
              {(['signin', 'signup'] as const).map((tab) => {
                const active = mode === tab;
                return (
                  <button
                    key={tab}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    onClick={() => switchMode(tab)}
                    className={`relative rounded-[9px] py-2 text-[13px] font-semibold transition-colors ${
                      active ? 'text-black' : 'text-[#4a5b6d] hover:text-black'
                    }`}
                  >
                    {active && (
                      <motion.span
                        layoutId="auth-mode-pill"
                        transition={{ type: 'spring', stiffness: 420, damping: 32 }}
                        className="absolute inset-0 rounded-[9px] bg-white shadow-[0_1px_4px_rgba(15,23,42,0.08)]"
                      />
                    )}
                    <span className="relative z-10">
                      {tab === 'signin' ? 'Sign In' : 'Sign Up'}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          <AnimatePresence mode="wait">
            {signupSuccessEmail ? (
              <motion.div
                key="signup-success"
                initial={{ opacity: 0, y: 10, scale: 0.98 }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                exit={{ opacity: 0, y: -8 }}
                transition={{ duration: 0.25 }}
                className="py-2"
              >
                <motion.div
                  initial={{ scale: 0.7, opacity: 0 }}
                  animate={{ scale: 1, opacity: 1 }}
                  transition={{ type: 'spring', stiffness: 320, damping: 20, delay: 0.05 }}
                  className="inline-flex h-12 w-12 items-center justify-center rounded-2xl border border-[#ff7a00]/25 bg-[#fff7f2] text-[#ff7a00] shadow-[0_6px_18px_rgba(255,122,0,0.12)]"
                >
                  <MailCheck className="h-6 w-6" />
                </motion.div>

                <h2 className="mt-4 font-editorial text-[28px] font-semibold leading-tight text-black">
                  You&apos;re all set
                </h2>
                <p className="mt-2 text-[14px] leading-relaxed text-[#4a5b6d]">
                  Thank you for signing up. You will receive an email at{' '}
                  <span className="font-semibold text-black">{signupSuccessEmail}</span> containing
                  your login details shortly.
                </p>

                <div className="mt-5 flex flex-wrap gap-2">
                  <span className="inline-flex items-center gap-1.5 rounded-[7px] border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-[11.5px] font-semibold text-emerald-700">
                    <Check className="h-3.5 w-3.5" />
                    Details recorded
                  </span>
                  <span className="inline-flex items-center gap-1.5 rounded-[7px] border border-[#ff7a00]/25 bg-[#fff7f2] px-2.5 py-1 text-[11.5px] font-semibold text-[#d36500]">
                    <Mail className="h-3.5 w-3.5" />
                    Credentials via email
                  </span>
                </div>

                <button
                  type="button"
                  onClick={handleBackToSignIn}
                  className="mt-6 inline-flex w-full items-center justify-center gap-2 rounded-[10px] bg-[#ff7a00] px-5 py-3 text-[14px] font-bold text-white shadow-[0_4px_14px_rgba(255,122,0,0.3)] transition-all hover:bg-[#e56d00]"
                >
                  <span>Back to Sign In</span>
                  <ArrowRight className="h-4 w-4" />
                </button>
              </motion.div>
            ) : mode === 'signin' || !canSignUp ? (
              <motion.div
                key="signin-form"
                initial={{ opacity: 0, x: -8 }}
                animate={{ opacity: 1, x: 0 }}
                exit={{ opacity: 0, x: 8 }}
                transition={{ duration: 0.2 }}
              >
                <h2 className="font-editorial text-[28px] font-semibold text-black">
                  Sign in
                </h2>
                <p className="mt-1 text-[13.5px] text-[#4a5b6d]">
                  Enter your credentials to continue.
                </p>

                <form onSubmit={handleSignInSubmit} className="mt-6 space-y-4">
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
                        {showPassword ? (
                          <EyeOff className="h-4 w-4" />
                        ) : (
                          <Eye className="h-4 w-4" />
                        )}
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

                {canSignUp && (
                  <p className="mt-5 text-center text-[12.5px] text-[#4a5b6d]">
                    New to Dark Data Solution?{' '}
                    <button
                      type="button"
                      onClick={() => switchMode('signup')}
                      className="font-semibold text-[#d36500] underline-offset-2 hover:underline"
                    >
                      Create an account
                    </button>
                  </p>
                )}
              </motion.div>
            ) : (
              <motion.div
                key="signup-form"
                initial={{ opacity: 0, x: 8 }}
                animate={{ opacity: 1, x: 0 }}
                exit={{ opacity: 0, x: -8 }}
                transition={{ duration: 0.2 }}
              >
                <div className="flex items-center justify-between gap-2">
                  <h2 className="font-editorial text-[28px] font-semibold text-black">
                    Get started
                  </h2>
                  <span className="inline-flex items-center gap-1 rounded-[5px] border border-[#ff7a00]/25 bg-[#fff7f2] px-2 py-0.5 text-[10.5px] font-bold text-[#d36500]">
                    <Sparkles className="h-3 w-3 text-[#ff7a00]" />
                    1 Free Audit
                  </span>
                </div>
                <p className="mt-1 text-[13.5px] text-[#4a5b6d]">
                  Enter your details and we&apos;ll email your login credentials.
                </p>

                <form onSubmit={handleSignUpSubmit} className="mt-5 space-y-3.5">
                  <div>
                    <label
                      htmlFor="signup-full-name"
                      className="mb-1.5 block text-[11px] font-bold uppercase tracking-[0.08em] text-[#4a5b6d]"
                    >
                      Full Name
                    </label>
                    <div className="relative flex items-center">
                      <User className="pointer-events-none absolute left-3.5 h-4 w-4 text-[#4a5b6d]" />
                      <input
                        id="signup-full-name"
                        type="text"
                        autoComplete="name"
                        value={fullName}
                        onChange={(e) => setFullName(e.target.value)}
                        disabled={signupSubmitting}
                        placeholder="Jane Doe"
                        className="w-full rounded-[10px] border border-[#d4d4d4] bg-[#fafafa] py-2.5 pl-10 pr-3.5 text-[14px] font-medium text-black placeholder-[#94a3b8] transition-all focus:border-[#ff7a00] focus:bg-white focus:outline-none focus:ring-4 focus:ring-[#ff7a00]/10"
                        required
                      />
                    </div>
                  </div>

                  <div>
                    <label
                      htmlFor="signup-email"
                      className="mb-1.5 block text-[11px] font-bold uppercase tracking-[0.08em] text-[#4a5b6d]"
                    >
                      Work Email
                    </label>
                    <div className="relative flex items-center">
                      <Mail className="pointer-events-none absolute left-3.5 h-4 w-4 text-[#4a5b6d]" />
                      <input
                        id="signup-email"
                        type="email"
                        autoComplete="email"
                        value={email}
                        onChange={(e) => setEmail(e.target.value)}
                        disabled={signupSubmitting}
                        placeholder="jane@retailer.com"
                        className="w-full rounded-[10px] border border-[#d4d4d4] bg-[#fafafa] py-2.5 pl-10 pr-3.5 text-[14px] font-medium text-black placeholder-[#94a3b8] transition-all focus:border-[#ff7a00] focus:bg-white focus:outline-none focus:ring-4 focus:ring-[#ff7a00]/10"
                        required
                      />
                    </div>
                  </div>

                  <div>
                    <label
                      htmlFor="signup-website"
                      className="mb-1.5 block text-[11px] font-bold uppercase tracking-[0.08em] text-[#4a5b6d]"
                    >
                      Company Website
                    </label>
                    <div className="relative flex items-center">
                      <Globe className="pointer-events-none absolute left-3.5 h-4 w-4 text-[#4a5b6d]" />
                      <input
                        id="signup-website"
                        type="text"
                        autoComplete="url"
                        value={companyWebsite}
                        onChange={(e) => setCompanyWebsite(e.target.value)}
                        disabled={signupSubmitting}
                        placeholder="https://www.retailer.com"
                        className="w-full rounded-[10px] border border-[#d4d4d4] bg-[#fafafa] py-2.5 pl-10 pr-3.5 text-[14px] font-medium text-black placeholder-[#94a3b8] transition-all focus:border-[#ff7a00] focus:bg-white focus:outline-none focus:ring-4 focus:ring-[#ff7a00]/10"
                        required
                      />
                    </div>
                  </div>

                  {/* Honeypot field to quietly catch automated form bots */}
                  <div className="sr-only" aria-hidden="true">
                    <label htmlFor="signup-website-confirm">Leave this field blank</label>
                    <input
                      id="signup-website-confirm"
                      type="text"
                      tabIndex={-1}
                      autoComplete="off"
                      value={websiteConfirm}
                      onChange={(e) => setWebsiteConfirm(e.target.value)}
                    />
                  </div>

                  {signupError && (
                    <div className="rounded-[10px] border border-red-200 bg-red-50 px-3.5 py-2.5 text-[13px] font-medium text-red-700">
                      {signupError}
                    </div>
                  )}

                  <button
                    type="submit"
                    disabled={signupSubmitting}
                    className="mt-1 inline-flex w-full items-center justify-center gap-2 rounded-[10px] bg-[#ff7a00] px-5 py-3 text-[14px] font-bold text-white shadow-[0_4px_14px_rgba(255,122,0,0.3)] transition-all hover:bg-[#e56d00] disabled:cursor-not-allowed disabled:opacity-60"
                  >
                    {signupSubmitting ? (
                      <>
                        <span className="h-4 w-4 animate-spin rounded-full border-2 border-white border-t-transparent" />
                        <span>Submitting request...</span>
                      </>
                    ) : (
                      <>
                        <span>Request Access</span>
                        <ArrowRight className="h-4 w-4" />
                      </>
                    )}
                  </button>
                </form>
              </motion.div>
            )}
          </AnimatePresence>
        </div>
      </motion.div>
    </div>
  );
};
