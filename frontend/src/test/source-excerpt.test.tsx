import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SourceExcerpt } from "../components/SourceExcerpt";

describe("source excerpts", () => {
  it("renders Document Intelligence HTML tables as accessible text cells", () => {
    render(<SourceExcerpt content={'Claim details<table><tr><th>Service</th><th>You may owe</th></tr><tr><td>MEDICINE</td><td>$1,000.00</td></tr></table>'} />);
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "You may owe" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "$1,000.00" })).toBeInTheDocument();
    expect(screen.queryByText(/<td>/)).not.toBeInTheDocument();
  });

  it("keeps partial HTML fragments readable without executing markup", () => {
    render(<SourceExcerpt content={'<th>You May Owe</th></tr><tr><td>MEDICINE</td><td>$1,000.00</td><script>alert(1)</script>'} />);
    expect(screen.getByText(/MEDICINE/)).toHaveTextContent("$1,000.00");
    expect(screen.queryByText(/alert\(1\)/)).not.toBeInTheDocument();
  });
});
