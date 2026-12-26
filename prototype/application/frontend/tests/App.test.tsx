import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { clearSession } from "../src/api/client";
import { MarkdownPreview } from "../src/features/Markdown";

const json = (body: unknown, status = 200, csrf?: string) =>
  new Response(JSON.stringify(body), { status, headers: csrf ? { "X-CSRF-Token": csrf } : {} });
const user = { id: "owner", display_name: "Тестовый пользователь", email: "owner@example.com" };
afterEach(() => {
  cleanup();
  clearSession();
  window.history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
});

describe("Веб-интерфейс", () => {
  it("загружает экран входа и сообщает о неверном пароле", async () => {
    const fetch = vi.fn().mockResolvedValueOnce(json({}, 401))
      .mockResolvedValueOnce(json({ code: "invalid_credentials", message: "Неверные данные" }, 401));
    vi.stubGlobal("fetch", fetch);
    render(<App />);
    expect(await screen.findByRole("heading", { name: "CodeAtlas" })).toBeDefined();
    fireEvent.change(screen.getByLabelText("Эл. почта"), { target: { value: "owner@example.com" } });
    fireEvent.change(screen.getByLabelText("Пароль"), { target: { value: "wrong" } });
    fireEvent.click(screen.getByRole("button", { name: /^Войти$/ }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Неверные данные");
  });

  it("использует CSRF при выходе и не оставляет список другого аккаунта", async () => {
    const fetch = vi.fn().mockImplementation(async (path: string) => {
      if (path === "/api/v1/users/me") return json(user, 200, "test-csrf");
      if (path.startsWith("/api/v1/projects")) return json({ items: [{ id: "p", name: "Личный проект", default_branch: "main" }], total: 1 });
      if (path === "/api/v1/auth/logout") return new Response(null, { status: 204 });
      throw new Error(path);
    });
    vi.stubGlobal("fetch", fetch);
    render(<App />);
    expect(await screen.findByRole("link", { name: "Личный проект" })).toBeDefined();
    fireEvent.click(screen.getByText(user.display_name));
    fireEvent.click(screen.getByRole("button", { name: "Выйти" }));
    await screen.findByRole("heading", { name: "Вход" });
    expect(screen.queryByText("Личный проект")).toBeNull();
    const call = fetch.mock.calls.find((args) => args[0] === "/api/v1/auth/logout");
    expect(call?.[1].headers.get("X-CSRF-Token")).toBe("test-csrf");
  });

  it("обрабатывает истечение сессии из прямой ссылки", async () => {
    window.history.replaceState(null, "", "/projects/old");
    const fetch = vi.fn().mockImplementation(async (path: string) => path === "/api/v1/users/me" ?
      json(user, 200, "old-csrf") : json({ code: "authentication_required" }, 401));
    vi.stubGlobal("fetch", fetch);
    render(<App />);
    expect(await screen.findByText("Сессия истекла. Войдите снова.")).toBeDefined();
    expect(await screen.findByRole("heading", { name: "Вход" })).toBeDefined();
  });

  it("показывает недоступность сервера вместо формы входа", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("network")));
    render(<App />);
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Не удалось связаться с сервером.");
  });
});

it("предпросмотр оставляет таблицы и код, но не загружает изображения и опасные ссылки", async () => {
  const { container } = render(<MarkdownPreview text={[
    "| x | y |", "|---|---|", "| 1 | 2 |", "", "```python", "print(2)", "```", "",
    "[Обычная](https://example.com/a) [Опасная](javascript:alert%281%29)",
    "![Внешняя](https://example.com/i.png)", "", "<iframe src=\"https://example.com\"></iframe>",
  ].join("\n")} />);
  expect(screen.getByRole("table")).toBeDefined();
  expect(container.querySelector("code")?.textContent).toBe("print(2)\n");
  expect(screen.getByRole("link", { name: "Обычная" }).getAttribute("href")).toBe("https://example.com/a");
  expect(screen.queryByRole("link", { name: "Опасная" })).toBeNull();
  expect(container.querySelector("img, iframe")).toBeNull();
});

it("показывает пустой список проектов", async () => {
  vi.stubGlobal("fetch", vi.fn().mockImplementation(async (path: string) =>
    path.endsWith("/me") ? json(user, 200, "csrf") : json({ items: [], total: 0 })));
  render(<App />);
  await waitFor(() => expect(screen.getByText(/Проектов пока нет/)).toBeDefined());
});
