"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { ChevronDownIcon, CloseIcon, GitHubIcon, MenuIcon } from "@/components/icons";
import { Logo } from "@/components/logo";
import { ThemeToggle } from "@/components/theme-toggle";
import { Preview } from "@/components/ui";
import { DOCS_URL, GITHUB_URL, PAGES, PRODUCTS } from "@/lib/site";

const link = "underline decoration-transparent decoration-2 underline-offset-4 transition-colors hover:decoration-current";

/** The pages the wide header names; the rest are in the phone menu and the footer. */
const BAR = PAGES.filter((p) => ["/pricing", "/security", "/compare"].includes(p.href));

type Open = "products" | "menu" | null;

/** A plain bar on the cyan field: wordmark, a few links, one action. Every page opens on the field. */
export function SiteHeader() {
  const [open, setOpen] = useState<Open>(null);
  const header = useRef<HTMLElement>(null);
  const productsButton = useRef<HTMLButtonElement>(null);
  const menuButton = useRef<HTMLButtonElement>(null);

  // Escape closes what is open and hands focus back to its button; a click elsewhere closes it too.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      (open === "products" ? productsButton : menuButton).current?.focus();
      setOpen(null);
    };
    const onPointer = (e: PointerEvent) => {
      if (!header.current?.contains(e.target as Node)) setOpen(null);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onPointer);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onPointer);
    };
  }, [open]);

  const toggle = (which: Exclude<Open, null>) => setOpen((now) => (now === which ? null : which));
  const close = () => setOpen(null);

  return (
    <header ref={header} className="relative z-30 bg-field text-field-ink">
      <nav aria-label="Main" className="frame flex h-16 items-center justify-between gap-4">
        <Link href="/" aria-label="KubeiQ home" className="press" onClick={close}>
          <Logo />
        </Link>
        <div className="flex items-center gap-1 sm:gap-2">
          <div className="hidden items-center gap-7 pr-4 text-lg font-semibold lg:flex">
            <div className="relative">
              <button
                ref={productsButton}
                type="button"
                aria-expanded={open === "products"}
                aria-controls="products-menu"
                onClick={() => toggle("products")}
                className="flex items-center gap-1 py-2"
              >
                Products
                <ChevronDownIcon
                  width={16}
                  height={16}
                  className={`transition-transform motion-reduce:transition-none ${open === "products" ? "rotate-180" : ""}`}
                />
              </button>
              <div id="products-menu" hidden={open !== "products"} className="absolute -left-6 top-full w-[620px] pt-2">
                <div className="grid grid-cols-2 bg-bg p-2 text-fg shadow-2xl shadow-shade">
                  {PRODUCTS.map(({ slug, name, description, preview }) => (
                    <Link
                      key={slug}
                      href={`/products/${slug}`}
                      onClick={close}
                      className="flex flex-col gap-0.5 px-4 py-3 transition-colors hover:bg-surface-2"
                    >
                      <span className="flex items-center gap-2 text-base font-bold">
                        {name}
                        {preview && <Preview />}
                      </span>
                      <span className="text-sm font-medium text-muted">{description}</span>
                    </Link>
                  ))}
                  <p className="col-span-2 px-4 pb-2 pt-1 text-sm font-medium text-subtle">
                    Every product is included in one install
                  </p>
                </div>
              </div>
            </div>
            {BAR.map((p) => (
              <Link key={p.href} href={p.href} className={link} onClick={close}>
                {p.label}
              </Link>
            ))}
            <a href={DOCS_URL} className={link}>
              Docs
            </a>
          </div>
          <a href={GITHUB_URL} aria-label="GitHub" className="press hidden p-2.5 hover:bg-field-deep sm:block">
            <GitHubIcon width={20} height={20} />
          </a>
          <ThemeToggle />
          <Link
            href="/install"
            onClick={close}
            className="press ml-1 inline-flex h-11 items-center bg-field-ink px-4 text-base font-bold text-field hover:bg-field-ink-deep sm:px-5"
          >
            Get Started
          </Link>
          <button
            ref={menuButton}
            type="button"
            aria-expanded={open === "menu"}
            aria-controls="site-menu"
            aria-label={open === "menu" ? "Close menu" : "Open menu"}
            onClick={() => toggle("menu")}
            className="press -mr-2 p-2.5 hover:bg-field-deep lg:hidden"
          >
            {open === "menu" ? <CloseIcon width={24} height={24} /> : <MenuIcon width={24} height={24} />}
          </button>
        </div>
      </nav>

      {/* The phone menu: a sheet of the page ground under the bar, with every link */}
      <div
        id="site-menu"
        hidden={open !== "menu"}
        className="absolute inset-x-0 top-full h-[calc(100svh_-_64px)] overflow-y-auto bg-bg text-fg shadow-2xl shadow-shade lg:hidden"
      >
        <nav aria-label="Menu" className="frame flex flex-col gap-8 py-8">
          <div className="flex flex-col">
            <p className="pb-2 text-base font-semibold text-muted">Products</p>
            {PRODUCTS.map(({ slug, name, description, preview }) => (
              <Link key={slug} href={`/products/${slug}`} onClick={close} className="flex flex-col gap-0.5 py-3">
                <span className="flex items-center gap-3 text-2xl font-extrabold tracking-[-0.03em]">
                  {name}
                  {preview && <Preview />}
                </span>
                <span className="text-base font-medium text-muted">{description}</span>
              </Link>
            ))}
          </div>
          <div className="grid grid-cols-2 gap-x-6 gap-y-1 text-xl font-bold">
            {PAGES.map((p) => (
              <Link key={p.href} href={p.href} onClick={close} className="py-2.5">
                {p.label}
              </Link>
            ))}
            <a href={DOCS_URL} className="py-2.5">
              Docs
            </a>
            <a href={GITHUB_URL} className="py-2.5">
              GitHub
            </a>
          </div>
        </nav>
      </div>
    </header>
  );
}
