# The first sector of the tests' own disk image. In real mode, with the BIOS:
# load the kernel, count this start on the disk, look at a USB stick, go on in C.
# (The BIOS drives whatever disk and USB controller the VM has.)

.set KERNEL, 0x10000
.set COUNTER, 0x7000        # sector 100: how often this disk was started
.set STICK, 0x7200          # the start of the stick's first file
.set LISTING, 0x7400        # the stick's list of files
.set STICKS, 0x7600         # 1: there was a stick

.code16
.globl _start
_start:
    cli
    xor %ax, %ax
    mov %ax, %ds
    mov %ax, %es
    mov %ax, %ss
    mov $0x7000, %sp
    sti
    mov %dl, drive
    mov $kernel, %si
    mov $0x42, %ah
    call disk
    mov $count, %si
    mov $0x42, %ah
    call disk
    incl COUNTER
    mov $count, %si
    mov $0x43, %ah
    call disk

    movl $0, STICKS
    cmpb $2, 0x475          # how many disks the BIOS found
    jb 2f
    movb $0x81, drive
    mov $listing, %si
    mov $0x42, %ah
    call disk
    mov $file, %si
    mov $0x42, %ah
    call disk
    jc 2f
    movl $1, STICKS
    # Written back in capitals, for the way out.
    mov $STICK, %di
    mov $512, %cx
1:  mov (%di), %al
    cmp $'a', %al
    jb 3f
    cmp $'z', %al
    ja 3f
    subb $32, (%di)
3:  inc %di
    loop 1b
    mov $file, %si
    mov $0x43, %ah
    call disk

2:  cli
    lgdt gdtr
    mov %cr0, %eax
    or $1, %al
    mov %eax, %cr0
    ljmp $8, $protected

disk:                       # ah: 0x42 read, 0x43 write; si: what
    xor %al, %al
    mov drive, %dl
    int $0x13
    ret

.code32
protected:
    mov $16, %ax
    mov %ax, %ds
    mov %ax, %es
    mov %ax, %ss
    mov $0x90000, %esp
    mov $KERNEL, %eax
    jmp *%eax

drive: .byte 0
.balign 4
kernel:  .word 16, KERNEL_SECTORS, 0, KERNEL >> 4
         .quad 1
count:   .word 16, 1, COUNTER, 0
         .quad 100
listing: .word 16, 1, LISTING, 0
         .quad STICK_ROOT
file:    .word 16, 1, STICK, 0
         .quad STICK_DATA
gdt:     .quad 0, 0x00CF9A000000FFFF, 0x00CF92000000FFFF
gdtr:    .word 23
         .long gdt
.org 510
.word 0xAA55
