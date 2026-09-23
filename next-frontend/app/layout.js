import "./globals.css";

export const metadata = {
  title: "Digital Cards IA — Cartões digitais profissionais",
  description: "Cartões digitais profissionais.",
};

export default function RootLayout({ children }) {
  return (
    <html lang="pt-BR">
      <body>{children}</body>
    </html>
  );
}
