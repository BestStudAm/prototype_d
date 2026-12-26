import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from "@tanstack/react-query";
import { Component, lazy, Suspense, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { createBrowserRouter, Link, Navigate, Route, RouterProvider, Routes, useLocation } from "react-router-dom";
import { api, ApiError, clearSession, type User } from "./api/client";
import { Button, Loading, Problem, useAction } from "./components/ui";
import { ProjectsPage, ProjectPage } from "./pages/Projects";
import { PromptsPage } from "./features/Prompts";

const DocumentPage = lazy(async () => ({ default: (await import("./pages/Document")).DocumentPage }));

class Boundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    return this.state.failed ? <p role="alert">Экран не удалось открыть. <Link to="/">К проектам</Link></p> : this.props.children;
  }
}

function AuthPage({ onLogin }: { onLogin: (user: User) => void }) {
  const [register, setRegister] = useState(false);
  const action = useAction();
  function submit(e: FormEvent<HTMLFormElement>) {
    const data = new FormData(e.currentTarget);
    const credentials = { email: data.get("email"), password: data.get("password") };
    void action.run(async () => {
      if (register) await api("/auth/register", {
        method: "POST", auth: false, body: { ...credentials, display_name: data.get("name") },
      });
      onLogin(await api<User>("/auth/login", { method: "POST", auth: false, body: credentials }));
    }, e);
  }
  return <main className="welcome" id="main">
    <div><p className="eyebrow">Рабочее пространство документации</p><h1>CodeAtlas</h1>
      <p className="intro">От публичного Python-репозитория до Markdown с проверяемыми источниками.</p></div>
    <form className="panel stack" onSubmit={submit}>
      <h2>{register ? "Регистрация" : "Вход"}</h2>
      {register && <label>Имя<input name="name" autoComplete="name" required maxLength={80} /></label>}
      <label>Эл. почта<input type="email" name="email" autoComplete="email" required /></label>
      <label>Пароль<input type="password" name="password" required minLength={register ? 12 : 1}
        autoComplete={register ? "new-password" : "current-password"} /></label>
      <Problem error={action.error} />
      <Button className="primary" type="submit" disabled={action.busy}>{register ? "Создать аккаунт" : "Войти"}</Button>
      <Button disabled={action.busy} onClick={() => setRegister(!register)}>
        {register ? "Уже есть аккаунт" : "Зарегистрироваться"}
      </Button>
    </form>
  </main>;
}

function Workspace() {
  const location = useLocation();
  const cache = useQueryClient();
  const logout = useAction();
  const [expired, setExpired] = useState(false);
  const session = useQuery({
    queryKey: ["session"], staleTime: Infinity,
    queryFn: async ({ signal }) => {
      try { return await api<User>("/users/me", { signal, auth: false }); }
      catch (error) { if (error instanceof ApiError && error.status === 401) return null; throw error; }
    },
  });
  function assign(user: User | null) {
    const scoped = { predicate: (query: { queryKey: readonly unknown[] }) => query.queryKey[0] !== "session" };
    void cache.cancelQueries(scoped);
    cache.removeQueries(scoped);
    cache.setQueryData(["session"], user);
  }
  useEffect(() => {
    const onExpired = () => {
      setExpired(true);
      assign(null);
    };
    window.addEventListener("codeatlas:expired", onExpired);
    return () => window.removeEventListener("codeatlas:expired", onExpired);
  }, [cache]);
  if (session.isPending) return <Loading />;
  if (session.error) return <main><Problem error={session.error} /><Button onClick={() => void session.refetch()}>Повторить</Button></main>;
  if (!session.data) return <>{expired && <p role="alert" className="session-alert">Сессия истекла. Войдите снова.</p>}
    <AuthPage onLogin={(user) => { setExpired(false); assign(user); }} /></>;
  return <>
    <a className="skip" href="#main">К содержимому</a>
    <header className="bar"><Link to="/" className="brand">CodeAtlas</Link>
      <nav aria-label="Основная навигация"><Link to="/">Проекты</Link><Link to="/prompts">Промпты</Link></nav>
      <details className="account"><summary>{session.data.display_name}</summary>
        <div className="panel stack"><span>{session.data.email}</span>
          <Button disabled={logout.busy} onClick={() => void logout.run(async () => {
            await api("/auth/logout", { method: "POST" }); clearSession(); assign(null);
          })}>Выйти</Button><Problem error={logout.error} />
        </div></details>
    </header>
    <main id="main"><Boundary key={location.pathname}><Suspense fallback={<Loading />}><Routes>
      <Route path="/" element={<ProjectsPage />} />
      <Route path="/projects/:id" element={<ProjectPage key={location.pathname} />} />
      <Route path="/documents/:id" element={<DocumentPage key={location.pathname} />} />
      <Route path="/prompts" element={<PromptsPage />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes></Suspense></Boundary></main>
  </>;
}

export function App() {
  const [client] = useState(() => new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  }));
  const [router] = useState(() => createBrowserRouter([{ path: "*", element: <Workspace /> }]));
  return <QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>;
}
