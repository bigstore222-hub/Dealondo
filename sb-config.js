// 딜온도 댓글 설정 — Supabase 공개 키만 넣는다. (service_role 키는 절대 넣지 말 것)
//  url      : Supabase Project URL (https://xxxx.supabase.co)
//  anonKey  : Project Settings → API Keys 의 anon(공개) 키. RLS 로 보호되므로 웹페이지에 공개돼도 된다.
//  providers: 로그인 버튼으로 보여 줄 방식. Supabase → Authentication → Sign In / Providers 에서 켠 것만 남긴다.
// url 이나 anonKey 가 비어 있으면 댓글 영역이 아예 나타나지 않는다.
window.DEALONDO_SUPABASE = {
  url: "https://bxjfkeacxgsqrgxjjpzi.supabase.co",
  anonKey: "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6ImJ4amZrZWFjeGdzcXJneGpqcHppIiwicm9sZSI6ImFub24iLCJpYXQiOjE3OTU5ODU0ODAsImV4cCI6MjExMTU2MTQ4MH0.a18JFPJRLwAXdeBD2s8JdRK8q0wDRUr9iu2-rsNwFEs",
  providers: ["google"],
};
// 목표가 알림 텔레그램 봇 아이디(@ 없이). 비워 두면 딜 페이지에 알림 버튼이 나오지 않는다.
window.DEALONDO_WATCH_BOT = "Dealondo_Call_bot";
