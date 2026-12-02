import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import { Login } from "./Console";

afterEach(() => vi.restoreAllMocks());

const json = (status: number, body: unknown) =>
  new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

describe("Login", () => {
  it("posts username and password, then reports who signed in", async () => {
    const calls: [string, RequestInit | undefined][] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      calls.push([String(input), init]);
      return String(input).endsWith("/ops/login") ? json(204, null) : json(200, { name: "sam", role: "agent" });
    });
    const onIn = vi.fn();
    render(<Login onIn={onIn} />);
    const submit = screen.getByText("Log in") as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: " sam " } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "staple paper clip 42" } });
    fireEvent.click(submit);
    await waitFor(() => expect(onIn).toHaveBeenCalledWith({ name: "sam", role: "agent" }));
    expect(JSON.parse(String(calls[0][1]?.body))).toEqual({ username: "sam", password: "staple paper clip 42" });
    expect((screen.getByLabelText("Password") as HTMLInputElement).type).toBe("password");
  });

  it("shows the server's error on a wrong password", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(json(401, { detail: "wrong username or password" }));
    const onIn = vi.fn();
    render(<Login onIn={onIn} />);
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "sam" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "nope" } });
    fireEvent.click(screen.getByText("Log in"));
    await waitFor(() => expect(screen.getByText(/wrong username or password/)).toBeTruthy());
    expect(onIn).not.toHaveBeenCalled();
  });
});
