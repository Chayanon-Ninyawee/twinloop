/* What the tests' VM runs: a console on the screen, the keyboard and the
 * serial line, with just enough drivers to see whether the VM tool works.
 * No library, no interrupts: it only polls.
 *
 *   set N, get       a number in memory (snapshots)
 *   color N          fill the screen with one of the 16 colors
 *   net A.B.C.D P    can this machine open a TCP connection to there?
 *   reboot, off, flood
 */

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;

static void outb(u16 p, u8 v) { __asm__ volatile("outb %0,%1" : : "a"(v), "Nd"(p)); }
static void outw(u16 p, u16 v) { __asm__ volatile("outw %0,%1" : : "a"(v), "Nd"(p)); }
static void outl(u16 p, u32 v) { __asm__ volatile("outl %0,%1" : : "a"(v), "Nd"(p)); }
static u8 inb(u16 p) { u8 v; __asm__ volatile("inb %1,%0" : "=a"(v) : "Nd"(p)); return v; }
static u16 inw(u16 p) { u16 v; __asm__ volatile("inw %1,%0" : "=a"(v) : "Nd"(p)); return v; }
static u32 inl(u16 p) { u32 v; __asm__ volatile("inl %1,%0" : "=a"(v) : "Nd"(p)); return v; }

void *memcpy(void *d, const void *s, u32 n) { u8 *a = d; const u8 *b = s; while (n--) *a++ = *b++; return d; }
void *memset(void *d, int c, u32 n) { u8 *a = d; while (n--) *a++ = c; return d; }

/* A clock that also runs right when the VM is slow: the PIT, 1193182 a second. */
static u32 ticks(void) {
    static u16 last; static u32 sum;
    outb(0x43, 0);
    u16 now = inb(0x40); now |= inb(0x40) << 8;
    sum += (u16)(last - now); last = now;
    return sum;
}
static void sleep(u32 ms) { u32 t = ticks(); while (ticks() - t < ms * 1193) ; }

/* -- output -- */

static u16 *const screen = (u16 *)0xB8000;
static u32 at;
static u16 look = 0x0700;

static void put(char c) {
    while (!(inb(0x3FD) & 0x20)) ;
    if (c == '\n') { outb(0x3F8, '\r'); while (!(inb(0x3FD) & 0x20)) ; }
    outb(0x3F8, c);
    if (c == '\n') at = (at / 80 + 1) * 80;
    else screen[at++] = look | (u8)c;
    if (at >= 80 * 25) {
        for (u32 i = 0; i < 80 * 24; i++) screen[i] = screen[i + 80];
        for (u32 i = 80 * 24; i < 80 * 25; i++) screen[i] = look | ' ';
        at = 80 * 24;
    }
}
static void say(const char *s) { while (*s) put(*s++); }
static void number(u32 n) { if (n > 9) number(n / 10); put('0' + n % 10); }
static void fill(u32 color) { look = color << 12 | (color > 6 ? 0 : 0x0F00); for (at = 0; at < 80 * 25; at++) screen[at] = look | ' '; at = 0; }

/* -- PCI -- */

static u32 pci(u32 dev, u32 reg) { outl(0xCF8, 0x80000000 | dev << 8 | reg); return inl(0xCFC); }
static u32 find(u32 mask, u32 what, u32 reg) {
    for (u32 dev = 0; dev < 256; dev++) if ((pci(dev, reg) & mask) == what) { outl(0xCF8, 0x80000000 | dev << 8 | 4); outl(0xCFC, 7); return dev; }
    return ~0u;
}

/* -- the USB tablet, on a UHCI controller -- */

struct td { volatile u32 link, status, token, buffer; } __attribute__((aligned(16)));
static struct td tds[3];
static u32 frames[1024] __attribute__((aligned(4096)));
static u8 setup[8] = {0, 9, 1, 0, 0, 0, 0, 0}, report[8], shown[8]; /* SET_CONFIGURATION 1 */
static u32 usb, toggle;

static void submit(u32 first) { for (u32 i = 0; i < 1024; i++) frames[i] = first; }
static void poll_again(void) {
    tds[2].link = 1; tds[2].token = 7 << 21 | toggle << 19 | 1 << 15 | 0x69; tds[2].buffer = (u32)report; tds[2].status = 3 << 27 | 1 << 23;
}
static void tablet_start(void) {
    u32 dev = find(0xFFFFFF00, 0x0C030000, 8);
    if (dev == ~0u) { say("no usb\n"); return; }
    usb = pci(dev, 0x20) & 0xFFE0;
    outw(usb, 4); sleep(20); outw(usb, 0); sleep(5);  /* start over: the BIOS used it */
    submit(1);
    outl(usb + 8, (u32)frames); outw(usb + 6, 0); outw(usb, 0xC1);
    outw(usb + 0x10, 0x200); sleep(50); outw(usb + 0x10, 0); sleep(5); outw(usb + 0x10, 4); sleep(20);
    tds[0].link = (u32)&tds[1] | 4; tds[0].token = 7 << 21 | 0x2D; tds[0].buffer = (u32)setup; tds[0].status = 3 << 27 | 1 << 23;
    tds[1].link = 1; tds[1].token = 0x7FFu << 21 | 1 << 19 | 0x69; tds[1].buffer = 0; tds[1].status = 3 << 27 | 1 << 23;
    submit((u32)&tds[0]);
    for (u32 i = 0; i < 500 && tds[1].status & 1 << 23; i++) sleep(1);
    submit(1); sleep(3);
    say(tds[1].status & 0xFF << 16 ? "no tablet\n" : "tablet\n");
    poll_again(); submit((u32)&tds[2]);
}
static void tablet(void) {
    if (!usb || tds[2].status & 1 << 23) return;
    if (!(tds[2].status & 0x7F << 16)) {
        toggle ^= 1;
        u32 same = 1;
        for (u32 i = 0; i < 5; i++) { same &= shown[i] == report[i]; shown[i] = report[i]; }
        if (!same) {
            say("mouse "); number(report[0]); put(' '); number(report[1] | report[2] << 8); put(' '); number(report[3] | report[4] << 8); put('\n');
        }
    }
    submit(1); sleep(2);
    poll_again(); submit((u32)&tds[2]);
}

/* -- the network card (e1000e) -- */

struct desc { u32 lo, hi; u16 len; u8 a, b, c, d; u16 e; } __attribute__((packed, aligned(16)));
static struct desc rx[8] __attribute__((aligned(128))), tx[8] __attribute__((aligned(128)));
static u8 in[8][2048] __attribute__((aligned(16))), out[2048], mac[6], gate[6];
static volatile u32 *card;
static u32 rx_at, tx_at, ip_id, known;
static const u8 ME[4] = {10, 0, 2, 15}, BOX[4] = {10, 0, 2, 2};
static u32 wanted, answer; /* our port; 1 yes, 2 no */

static void net_start(void) {
    u32 dev = find(0xFFFFFFFF, 0x10D38086, 0);
    if (dev == ~0u) return;
    card = (u32 *)(pci(dev, 0x10) & ~15u);
    card[0] |= 1 << 26; sleep(20);
    card[0xD8 / 4] = ~0u; card[0] |= 0x40;
    u32 lo = card[0x5400 / 4], hi = card[0x5404 / 4];
    for (u32 i = 0; i < 6; i++) mac[i] = i < 4 ? lo >> 8 * i : hi >> 8 * (i - 4);
    for (u32 i = 0; i < 8; i++) { rx[i].lo = (u32)in[i]; rx[i].hi = 0; }
    card[0x2800 / 4] = (u32)rx; card[0x2804 / 4] = 0; card[0x2808 / 4] = sizeof rx; card[0x2810 / 4] = 0; card[0x2818 / 4] = 7;
    card[0x3800 / 4] = (u32)tx; card[0x3804 / 4] = 0; card[0x3808 / 4] = sizeof tx; card[0x3810 / 4] = 0; card[0x3818 / 4] = 0;
    card[0x100 / 4] = 1 << 1 | 1 << 3 | 1 << 15; card[0x400 / 4] = 1 << 1 | 1 << 3 | 0x0F << 4 | 0x40 << 12;
    say("network card\n");
}
static void send(u32 len) {
    tx[tx_at].lo = (u32)out; tx[tx_at].hi = 0; tx[tx_at].len = len < 60 ? 60 : len; tx[tx_at].b = 1 | 2 | 8; tx[tx_at].c = 0;
    u32 i = tx_at; tx_at = (tx_at + 1) % 8; card[0x3818 / 4] = tx_at;
    for (u32 n = 0; n < 1000 && !(*(volatile u8 *)&tx[i].c & 1); n++) sleep(1);
}
static u16 sum(const u8 *p, u32 n, u32 s) {
    for (u32 i = 0; i < n; i += 2) s += p[i] << 8 | (i + 1 < n ? p[i + 1] : 0);
    while (s >> 16) s = (s & 0xFFFF) + (s >> 16);
    return ~s;
}
static void two(u8 *p, u32 v) { p[0] = v >> 8; p[1] = v; }
static void arp(u32 op, const u8 *to, const u8 *ip) {
    static const u8 head[8] = {0, 1, 8, 0, 6, 4, 0, 1};
    memset(out, 0, 60); memset(out, 0xFF, 6);
    if (op == 2) memcpy(out, to, 6);
    memcpy(out + 6, mac, 6); two(out + 12, 0x0806); memcpy(out + 14, head, 8); out[21] = op;
    memcpy(out + 22, mac, 6); memcpy(out + 28, ME, 4); if (op == 2) memcpy(out + 32, to, 6); memcpy(out + 38, ip, 4);
    send(42);
}
static void tcp(const u8 *ip, u32 from, u32 port, u32 flags) {
    u8 *i = out + 14, *t = out + 34;
    memset(out, 0, 60); memcpy(out, gate, 6); memcpy(out + 6, mac, 6); two(out + 12, 0x0800);
    i[0] = 0x45; two(i + 2, 40); two(i + 4, ++ip_id); i[8] = 64; i[9] = 6; memcpy(i + 12, ME, 4); memcpy(i + 16, ip, 4); two(i + 10, sum(i, 20, 0));
    two(t, from); two(t + 2, port); two(t + 6, 77); t[12] = 0x50; t[13] = flags; two(t + 14, 8192);
    two(t + 16, sum(i + 12, 28, 6 + 20));
    send(54);
}
static void net(void) {
    if (!card || !(*(volatile u8 *)&rx[rx_at].c & 1)) return;
    u8 *p = in[rx_at];
    u32 kind = p[12] << 8 | p[13];
    if (kind == 0x0806 && p[21] == 2) { memcpy(gate, p + 22, 6); known = 1; }
    if (kind == 0x0806 && p[21] == 1 && p[41] == ME[3]) arp(2, p + 22, p + 28);
    if (kind == 0x0800 && p[23] == 1 && p[34] == 3) answer = 2;   /* ICMP: unreachable */
    if (kind == 0x0800 && p[23] == 6) {
        u8 *t = p + 14 + (p[14] & 15) * 4;
        u32 port = t[2] << 8 | t[3];
        if (port == wanted) answer = (t[13] & 0x12) == 0x12 ? 1 : 2;
        else if (t[13] == 2) { say("asked for port "); number(port); put('\n'); }
    }
    rx[rx_at].c = 0; card[0x2818 / 4] = rx_at; rx_at = (rx_at + 1) % 8;
}
static void connect(const u8 *ip, u32 port) {
    static u32 mine = 40000;
    if (!card) { say("no network card\n"); return; }
    for (u32 n = 0; n < 5 && !known; n++) { arp(1, 0, BOX); for (u32 i = 0; i < 200 && !known; i++) { net(); sleep(1); } }
    if (!known) { say("no answer at all\n"); return; }
    wanted = ++mine; answer = 0;
    tcp(ip, wanted, port, 2);
    for (u32 i = 0; i < 4000 && !answer; i++) { net(); sleep(1); }
    say(answer == 1 ? "reached\n" : answer == 2 ? "refused\n" : "no answer\n");
}

/* -- commands -- */

static u32 value, held_shift, size;
static char line[1100];
static const char plain[] = "\0\0331234567890-=\b\tqwertyuiop[]\n\0asdfghjkl;'`\0\\zxcvbnm,./\0\0\0 ";
static const char upper[] = "\0\033!@#$%^&*()_+\b\tQWERTYUIOP{}\n\0ASDFGHJKL:\"~\0|ZXCVBNM<>?\0\0\0 ";

static int is(const char *word) { u32 i = 0; while (word[i] && word[i] == line[i]) i++; return !word[i]; }
static u32 read_number(const char **p) { u32 n = 0; while (**p >= '0' && **p <= '9') n = n * 10 + *(*p)++ - '0'; if (**p) (*p)++; return n; }

static void run(void) {
    const char *p = line;
    line[size] = 0;
    if (is("set ")) { p += 4; value = read_number(&p); }
    if (is("set ") || is("get")) { say("value "); number(value); put('\n'); }
    else if (is("color ")) { p += 6; fill(read_number(&p) & 15); say("done\n"); }
    else if (is("net ")) {
        u8 ip[4];
        p += 4;
        for (u32 i = 0; i < 4; i++) ip[i] = read_number(&p);
        connect(ip, read_number(&p));
    }
    else if (is("reboot")) outb(0xCF9, 6);
    else if (is("off")) outw(0x604, 0x2000);
    else if (is("flood")) for (u32 i = 0; i < 700000; i++) outb(0x3F8, i % 100 ? 'x' : '\n');
    else { say("typed: "); say(line); put('\n'); }
    size = 0;
}
static void got(char c) {
    if (c == '\r') c = '\n';
    if (c == '\n') { put('\n'); run(); }
    else if (c && size < sizeof line - 1) { line[size++] = c; put(c); }
}

__attribute__((section(".first"))) void start(void) {
    u32 *count = (u32 *)0x7000, *sticks = (u32 *)0x7600;
    char *file = (char *)0x7200;
    extern char bss_start[], bss_end[];
    memset(bss_start, 0, bss_end - bss_start);
    outb(0x3F9, 0); outb(0x3FB, 0x80); outb(0x3F8, 1); outb(0x3F9, 0); outb(0x3FB, 3); outb(0x3FA, 7);
    fill(0);
    say("start "); number(*count); put('\n');
    if (*sticks) { say("stick: "); for (u32 i = 0; i < 60 && file[i] >= ' '; i++) put(file[i]); put('\n'); }
    tablet_start(); net_start();
    say("ready\n");
    for (;;) {
        tablet(); net();
        if (inb(0x3FD) & 1) got(inb(0x3F8));
        u8 st = inb(0x64);
        if (st & 1) {
            u8 k = inb(0x60);
            if (st & 0x20) continue;
            if ((k & 0x7F) == 0x2A || (k & 0x7F) == 0x36) held_shift = !(k & 0x80);
            else if (k == 0x3B) say("F1\n");
            else if (k < sizeof plain - 1) got(held_shift ? upper[k] : plain[k]);
        }
    }
}
