// The expiry notice (MAIL-11): one case per server level, with the days around each threshold.
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { MailExpiry } from "@/api/types";
import { MailExpiryNotice } from "./MailExpiryNotice";

function expiry(days: number, level: MailExpiry["level"]): MailExpiry {
  return { days_left: days, expires_on: "2026-12-14", level };
}

describe("MailExpiryNotice", () => {
  it.each([
    [31, "none"],
    [60, "none"],
  ] as const)("%i days (%s) renders nothing", (days, level) => {
    const { container } = render(
      <MailExpiryNotice expiry={expiry(days, level)} />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing without an expiry", () => {
    const { container: none } = render(<MailExpiryNotice expiry={null} />);
    expect(none).toBeEmptyDOMElement();
    const { container: absent } = render(
      <MailExpiryNotice expiry={undefined} />,
    );
    expect(absent).toBeEmptyDOMElement();
  });

  it.each([30, 8])(
    "%i days is a warning that says to replace it before then",
    (days) => {
      render(<MailExpiryNotice expiry={expiry(days, "warning")} />);
      const alert = screen.getByRole("status");
      expect(alert).toHaveTextContent(
        `Entra client secret expires in ${String(days)} days`,
      );
      expect(alert).toHaveTextContent("Replace it before then.");
      expect(alert).toHaveTextContent("Dec 14, 2026");
      expect(alert).toHaveTextContent("Warning:");
      expect(screen.queryByRole("alert")).toBeNull();
    },
  );

  it.each([7, 2])("%i days is danger that says to replace it now", (days) => {
    render(<MailExpiryNotice expiry={expiry(days, "danger")} />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(
      `Entra client secret expires in ${String(days)} days`,
    );
    expect(alert).toHaveTextContent("Replace it now.");
    expect(alert).toHaveTextContent("Error:");
  });

  it("1 day reads in the singular", () => {
    render(<MailExpiryNotice expiry={expiry(1, "danger")} />);
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Entra client secret expires in 1 day",
    );
    expect(screen.getByRole("alert")).not.toHaveTextContent("1 days");
  });

  it.each([0, -3])("%i days is the expired danger notice", (days) => {
    render(<MailExpiryNotice expiry={expiry(days, "expired")} />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Entra client secret has expired");
    expect(alert).toHaveTextContent(
      "Mail through Microsoft Graph will fail until you replace the secret.",
    );
  });

  it("takes the level from the server, not from the days", () => {
    // 5 days left would be danger by the numbers; the server said warning, so it is a warning.
    render(<MailExpiryNotice expiry={expiry(5, "warning")} />);
    expect(screen.getByRole("status")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("renders the action slot at every level", () => {
    const levels = [
      expiry(20, "warning"),
      expiry(3, "danger"),
      expiry(0, "expired"),
    ];
    for (const level of levels) {
      const { unmount } = render(
        <MailExpiryNotice
          expiry={level}
          action={<a href="/admin/settings?tab=mail">Replace client secret</a>}
        />,
      );
      expect(
        screen.getByRole("link", { name: "Replace client secret" }),
      ).toBeInTheDocument();
      unmount();
    }
  });

  it("can be dismissed at the warning level only", async () => {
    const user = userEvent.setup();
    const onDismiss = vi.fn();
    const { unmount } = render(
      <MailExpiryNotice expiry={expiry(30, "warning")} onDismiss={onDismiss} />,
    );
    await user.click(screen.getByRole("button", { name: "Dismiss alert" }));
    expect(onDismiss).toHaveBeenCalledOnce();
    unmount();
    for (const level of [expiry(7, "danger"), expiry(0, "expired")]) {
      const view = render(
        <MailExpiryNotice expiry={level} onDismiss={onDismiss} />,
      );
      expect(
        screen.queryByRole("button", { name: "Dismiss alert" }),
      ).toBeNull();
      view.unmount();
    }
  });

  it("shows a date it cannot parse as it came", () => {
    render(
      <MailExpiryNotice
        expiry={{ days_left: 10, expires_on: "not-a-date", level: "warning" }}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("on not-a-date.");
  });
});
