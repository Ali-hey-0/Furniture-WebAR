"use client";

import Link from "next/link";
import { ARJS_HIRO_IMAGE_URL } from "@/lib/arConstants";
import styles from "./PrintableMarker.module.css";

export function PrintableMarker() {
  return (
    <main className={styles.page}>
      <section className={styles.toolbar} aria-label="ابزار چاپ نشانگر">
        <div>
          <strong>نشانگر استاندارد ARCore WebAR</strong>
          <span>کاغذ A4، چاپ واقعی ۱۰۰٪، بدون Fit to page</span>
        </div>
        <button type="button" onClick={() => window.print()}>
          چاپ نشانگر
        </button>
        <Link href="/">بازگشت</Link>
      </section>

      <section className={styles.sheet} aria-label="برگه A4 نشانگر Hiro">
        <img
          src={ARJS_HIRO_IMAGE_URL}
          alt="نشانگر Hiro قابل چاپ"
          width={2000}
          height={2000}
        />
        <div className={styles.printNote}>
          <strong>ARCore WebAR — نشانگر کف</strong>
          <span>
            پس از چاپ، ضلع خارجی مربع سیاه را اندازه بگیرید: ۱۸ سانتی‌متر
          </span>
          <span>برگه باید صاف، بدون خمیدگی و با نور یکنواخت روی کف باشد.</span>
        </div>
      </section>
    </main>
  );
}
