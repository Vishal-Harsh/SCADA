import type { Metadata } from "next";
import localFont from "next/font/local";
import "./globals.css";

const anton = localFont({
  src: "./fonts/anton-latin.woff2",
  variable: "--font-anton",
  weight: "400",
  display: "swap",
});

const bebas = localFont({
  src: "./fonts/bebasneue-latin.woff2",
  variable: "--font-bebas",
  weight: "400",
  display: "swap",
});

export const metadata: Metadata = {
  title: "SCADA | Equipment Operations",
  description:
    "Equipment identity, validated readings, and recorded alarm workflows.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      className={`${anton.variable} ${bebas.variable} h-full antialiased`}
    >
      <body className="min-h-full flex flex-col">{children}</body>
    </html>
  );
}
