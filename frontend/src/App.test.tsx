import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import App from "./App";

describe("App", () => {
  it("renders the foundation heading", () => {
    render(<App />);

    expect(screen.getByRole("heading", { name: /finance dashboard/i })).toBeInTheDocument();
  });

  it("communicates the privacy boundary", () => {
    render(<App />);

    expect(screen.getByText(/raw transactions, merchant names/i)).toBeInTheDocument();
  });
});
