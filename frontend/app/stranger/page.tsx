'use client';

import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { getToken } from '@/lib/auth';

type Msg = { id: number; mine: boolean; text: string; ai?: boolean; seen?: boolean };
type Phase = 'idle' | 'waiting' | 'chatting' | 'left' | 'reported' | 'stopped';

const TIPS = [
  'কখনো ফোন নম্বর, ঠিকানা বা ব্যক্তিগত তথ্য শেয়ার করবেন না।',
  'Stranger-এর সাথে একা দেখা করতে রাজি হবেন না।',
  'খারাপ আচরণ হলে Report চাপুন — chat বন্ধ হয়ে যাবে।',
  'ভদ্রভাবে কথা বলুন, আড্ডা জমবে।',
];

function wsUrl(): string {
  const env = process.env.NEXT_PUBLIC_WS_URL;
  const base = env ? env.replace(/\/$/, '') : `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}`;
  const token = getToken();
  return `${base}/ws/stranger${token ? `?token=${encodeURIComponent(token)}` : ''}`;
}

export default function StrangerPage() {
  const [phase, setPhase] = useState<Phase>('idle');
  const [online, setOnline] = useState(0);
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [input, setInput] = useState('');
  const [typing, setTyping] = useState(false);
  const [gender, setGender] = useState('any');
  const [lookingFor, setLookingFor] = useState('any');
  const [partnerAi, setPartnerAi] = useState(false);
  const [warn, setWarn] = useState('');
  const [tipIdx, setTipIdx] = useState(0);
  const wsRef = useRef<WebSocket | null>(null);
  const idRef = useRef(0);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const typingTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const t = setInterval(() => setTipIdx((i) => (i + 1) % TIPS.length), 8000);
    return () => clearInterval(t);
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [msgs, typing]);

  function connect() {
    if (wsRef.current && wsRef.current.readyState <= 1) return wsRef.current;
    const ws = new WebSocket(wsUrl());
    wsRef.current = ws;
    ws.onmessage = (ev) => {
      let d: any;
      try { d = JSON.parse(ev.data); } catch { return; }
      if (d.type === 'hello' || d.type === 'online') setOnline(d.online ?? d.count ?? 0);
      if (d.type === 'waiting') setPhase('waiting');
      if (d.type === 'matched') {
        setMsgs([]);
        setPartnerAi(!!d.ai);
        setPhase('chatting');
      }
      if (d.type === 'msg') {
        setTyping(false);
        setMsgs((m) => [...m, { id: ++idRef.current, mine: false, text: d.text, ai: !!d.ai }]);
        send({ type: 'seen' });
      }
      if (d.type === 'typing') {
        setTyping(true);
        if (typingTimer.current) clearTimeout(typingTimer.current);
        typingTimer.current = setTimeout(() => setTyping(false), 2500);
      }
      if (d.type === 'seen') {
        setMsgs((m) => m.map((x) => (x.mine ? { ...x, seen: true } : x)));
      }
      if (d.type === 'partner_left') setPhase('left');
      if (d.type === 'reported') setPhase('reported');
      if (d.type === 'stopped') setPhase('stopped');
      if (d.type === 'warn') {
        setWarn(d.text || '');
        setTimeout(() => setWarn(''), 4000);
      }
    };
    ws.onclose = () => { wsRef.current = null; };
    return ws;
  }

  function send(payload: object) {
    const ws = connect();
    const body = JSON.stringify(payload);
    if (ws.readyState === 1) ws.send(body);
    else ws.addEventListener('open', () => ws.send(body), { once: true });
  }

  function start() {
    setMsgs([]);
    setPhase('waiting');
    send({ type: 'start', gender, lookingFor });
  }

  function next() {
    setMsgs([]);
    setPhase('waiting');
    send({ type: 'next' });
  }

  function stop() {
    send({ type: 'stop' });
    setPhase('stopped');
  }

  function report() {
    send({ type: 'report', reason: 'user report' });
  }

  function sendMsg() {
    const text = input.trim();
    if (!text || phase !== 'chatting') return;
    setMsgs((m) => [...m, { id: ++idRef.current, mine: true, text }]);
    setInput('');
    send({ type: 'msg', text });
  }

  const selectCls = 'rounded-lg bg-zinc-800 px-3 py-2 text-sm text-zinc-100 outline-none';

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-2xl flex-col bg-zinc-950 text-zinc-100">
      <header className="flex items-center justify-between border-b border-zinc-800 px-4 py-3">
        <div>
          <h1 className="text-lg font-bold">Vibe Stranger Chat</h1>
          <p className="text-xs text-emerald-400">● {online.toLocaleString()} online</p>
        </div>
        <Link href="/chat" className="rounded-lg bg-zinc-800 px-3 py-2 text-sm">Vibe Chat</Link>
      </header>

      <div className="mx-4 mt-3 rounded-xl bg-indigo-950 px-4 py-2 text-center text-sm text-indigo-200">
        {TIPS[tipIdx]}
      </div>

      {phase === 'idle' || phase === 'stopped' || phase === 'reported' ? (
        <section className="flex flex-1 flex-col items-center justify-center gap-4 px-6 text-center">
          <p className="text-zinc-300">অচেনা কারও সাথে আড্ডা দিন — নাম-পরিচয় ছাড়াই।</p>
          <div className="flex flex-wrap items-center justify-center gap-3">
            <label className="text-sm text-zinc-400">আমি
              <select className={selectCls} value={gender} onChange={(e) => setGender(e.target.value)}>
                <option value="any">বলবো না</option>
                <option value="male">ছেলে</option>
                <option value="female">মেয়ে</option>
              </select>
            </label>
            <label className="text-sm text-zinc-400">খুঁজছি
              <select className={selectCls} value={lookingFor} onChange={(e) => setLookingFor(e.target.value)}>
                <option value="any">যে কেউ</option>
                <option value="male">ছেলে</option>
                <option value="female">মেয়ে</option>
              </select>
            </label>
          </div>
          <button onClick={start} className="rounded-full bg-emerald-500 px-8 py-3 text-base font-bold text-zinc-950">
            Start Chatting
          </button>
          {phase === 'reported' && <p className="text-sm text-zinc-400">Report পাঠানো হয়েছে। ধন্যবাদ।</p>}
        </section>
      ) : (
        <>
          <div className="px-4 pt-3 text-center text-sm text-zinc-400">
            {phase === 'waiting' && (
              <span>
                Stranger খুঁজছি… (Online: {online})
                <span className="block text-xs text-zinc-500">
                  {online <= 1
                    ? 'এখন শুধু তুমিই আছো — বন্ধুকে এই link পাঠাও: vibe.rifatai.shop/stranger'
                    : 'আরেকজন এলেই match হয়ে যাবে। ২০ সেকেন্ড পর gender filter ছাড়াই match হবে।'}
                </span>
              </span>
            )}
            {phase === 'chatting' && (partnerAi ? 'আপনি Vibe AI-এর সাথে কথা বলছেন (AI partner)' : 'আপনি একজন stranger-এর সাথে কথা বলছেন। Say hi!')}
            {phase === 'left' && 'Stranger চলে গেছে।'}
            {typing && phase === 'chatting' && <span className="block text-emerald-400">Stranger is typing…</span>}
          </div>

          <div className="flex-1 space-y-2 overflow-y-auto px-4 py-4">
            {msgs.map((m) => (
              <div key={m.id} className={m.mine ? 'flex justify-end' : 'flex justify-start'}>
                <div className={m.mine ? 'max-w-[75%] rounded-2xl bg-emerald-500 px-4 py-2 text-zinc-950' : 'max-w-[75%] rounded-2xl bg-zinc-800 px-4 py-2 text-zinc-100'}>
                  <p className="whitespace-pre-wrap break-words text-[15px]">{m.text}</p>
                  {m.mine && m.seen && <p className="text-right text-[11px] opacity-70">Seen</p>}
                  {m.ai && <p className="text-[11px] opacity-70">Vibe AI</p>}
                </div>
              </div>
            ))}
            <div ref={bottomRef} />
          </div>

          {warn && <p className="px-4 pb-1 text-center text-sm text-amber-400">{warn}</p>}

          <div className="flex items-center gap-2 border-t border-zinc-800 px-3 py-3">
            <button onClick={next} className="rounded-full bg-rose-600 px-4 py-2.5 text-sm font-bold">Next</button>
            <input
              value={input}
              onChange={(e) => { setInput(e.target.value); send({ type: 'typing' }); }}
              onKeyDown={(e) => { if (e.key === 'Enter') sendMsg(); }}
              placeholder="Type a message…"
              disabled={phase !== 'chatting'}
              className="flex-1 rounded-full bg-zinc-800 px-4 py-2.5 text-[15px] outline-none disabled:opacity-50"
            />
            <button onClick={sendMsg} disabled={phase !== 'chatting'} className="rounded-full bg-emerald-500 px-4 py-2.5 text-sm font-bold text-zinc-950 disabled:opacity-50">Send</button>
          </div>
          <div className="flex items-center justify-between px-4 pb-4 text-sm">
            <button onClick={report} className="text-zinc-400 underline">Report</button>
            <button onClick={stop} className="text-zinc-400 underline">Stop</button>
          </div>
        </>
      )}
    </main>
  );
}
