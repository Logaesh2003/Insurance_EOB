import { useMemo, useState, type FormEvent } from "react";
import { Link, Navigate, useNavigate } from "react-router-dom";
import { AlertCircle, Loader2, Lock, User as UserIcon } from "lucide-react";
import { ApiClientError, authApi } from "../api/client";
import { BrandMark } from "../components/BrandMark";
import { useAuth } from "../hooks/useAuth";

interface AuthPageProps {
  mode: "login" | "register";
}

function evaluatePasswordStrength(password: string): {
  score: number;
  label: string;
  barColor: string;
} {
  if (!password) return { score: 0, label: "", barColor: "bg-slate-200" };
  let score = 0;
  if (password.length >= 8) score += 1;
  if (password.length >= 12) score += 1;
  if (/[A-Z]/.test(password) && /[a-z]/.test(password)) score += 1;
  if (/\d/.test(password) || /[^A-Za-z0-9]/.test(password)) score += 1;

  if (score <= 1) return { score: 1, label: "Weak", barColor: "bg-rose-500" };
  if (score === 2) return { score: 2, label: "Fair", barColor: "bg-amber-500" };
  if (score === 3) return { score: 3, label: "Good", barColor: "bg-indigo-500" };
  return { score: 4, label: "Strong", barColor: "bg-emerald-600" };
}

export function AuthPage({ mode }: AuthPageProps) {
  const { user, isBootstrapping, setSession } = useAuth();
  const navigate = useNavigate();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const strength = useMemo(() => evaluatePasswordStrength(password), [password]);

  if (!isBootstrapping && user) {
    return <Navigate to="/workspace" replace />;
  }

  const isRegister = mode === "register";

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);

    const trimmedUser = username.trim().toLowerCase();
    if (trimmedUser.length < 3) {
      setError("Username must be at least 3 characters.");
      return;
    }
    if (isRegister && password.length < 8) {
      setError("Password must be at least 8 characters.");
      return;
    }

    setSubmitting(true);
    try {
      const resp = isRegister
        ? await authApi.register(trimmedUser, password)
        : await authApi.login(trimmedUser, password);
      setSession(resp);
      navigate("/workspace", { replace: true });
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError(err.message);
      } else {
        setError("Unable to reach authentication service. Please try again.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen flex-col justify-center bg-slate-50 px-4 py-12 sm:px-6">
      <div className="mx-auto w-full max-w-md">
        <div className="mb-6 flex items-center justify-center gap-2.5">
          <BrandMark className="h-9 w-9" />
          <span className="text-xl font-semibold tracking-tight text-slate-900">ClarityEOB</span>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-7 sm:p-8">
          <h1 className="text-xl font-semibold text-slate-900">
            {isRegister ? "Create your account" : "Sign in to your account"}
          </h1>
          <p className="mt-1.5 text-sm text-slate-600">
            {isRegister
              ? "Upload up to 3 EOB statements and get clear, source-cited answers."
              : "Access your private EOB breakdowns and grounded Q&A workspace."}
          </p>

          <form onSubmit={handleSubmit} className="mt-6 space-y-4" noValidate>
            <div>
              <label htmlFor="auth-username" className="block text-xs font-medium text-slate-700">
                Username
              </label>
              <div className="relative mt-1.5">
                <UserIcon className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
                <input
                  id="auth-username"
                  name="username"
                  type="text"
                  autoComplete="username"
                  required
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="e.g. alex_member"
                  className="w-full rounded-xl border border-slate-200 bg-slate-50/50 py-2 pl-9 pr-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:bg-white focus:outline-none"
                />
              </div>
              {isRegister ? (
                <p className="mt-1 text-[11px] text-slate-500">
                  3–32 characters using lowercase letters, numbers, &quot;.&quot;, &quot;_&quot;, or &quot;-&quot;.
                </p>
              ) : null}
            </div>

            <div>
              <label htmlFor="auth-password" className="block text-xs font-medium text-slate-700">
                Password
              </label>
              <div className="relative mt-1.5">
                <Lock className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
                <input
                  id="auth-password"
                  name="password"
                  type="password"
                  autoComplete={isRegister ? "new-password" : "current-password"}
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder={isRegister ? "Minimum 8 characters" : "Enter your password"}
                  className="w-full rounded-xl border border-slate-200 bg-slate-50/50 py-2 pl-9 pr-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:bg-white focus:outline-none"
                />
              </div>

              {isRegister && password.length > 0 ? (
                <div className="mt-2" aria-live="polite">
                  <div className="grid grid-cols-4 gap-1.5">
                    {[1, 2, 3, 4].map((level) => (
                      <div
                        key={level}
                        className={`h-1.5 rounded-full transition-colors ${
                          strength.score >= level ? strength.barColor : "bg-slate-200"
                        }`}
                      />
                    ))}
                  </div>
                  <p className="mt-1 text-[11px] text-slate-600">
                    Password strength: <span className="font-medium">{strength.label}</span>
                  </p>
                </div>
              ) : null}
            </div>

            {error ? (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-800"
              >
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
                <span>{error}</span>
              </div>
            ) : null}

            <button
              type="submit"
              disabled={submitting}
              className="flex w-full items-center justify-center gap-2 rounded-xl bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:opacity-60"
            >
              {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
              <span>{isRegister ? "Create account" : "Sign in"}</span>
            </button>
          </form>

          <div className="mt-5 border-t border-slate-100 pt-4 text-center text-xs text-slate-600">
            {isRegister ? (
              <>
                Already have an account?{" "}
                <Link to="/login" className="font-semibold text-indigo-600 hover:text-indigo-700">
                  Sign in
                </Link>
              </>
            ) : (
              <>
                Need a free account?{" "}
                <Link to="/register" className="font-semibold text-indigo-600 hover:text-indigo-700">
                  Create one
                </Link>
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
