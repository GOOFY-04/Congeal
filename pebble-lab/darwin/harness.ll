; Local ABI tests. This entry point is not the macOS GUI entry point.
@name = private constant [9 x i8] c"NSString\00"
@sel1 = private constant [22 x i8] c"stringWithUTF8String:\00"
@sel2 = private constant [7 x i8] c"length\00"
@str = private constant [9 x i8] c"Pebble\C2\AE\00"
@msg = private constant [15 x i8] c"Pebble arm64!\0A\00"
declare ptr @objc_getClass(ptr)
declare ptr @sel_registerName(ptr)
declare ptr @objc_msgSend(ptr,ptr,ptr,ptr)
declare ptr @MTLCreateSystemDefaultDevice()
@libsel = private constant [26 x i8] c"newLibraryWithFile:error:\00"
@fnsel = private constant [21 x i8] c"newFunctionWithName:\00"
@libname = private constant [16 x i8] c"Pebble.metallib\00"
@fnname = private constant [7 x i8] c"sky_fs\00"
@releaseName = private constant [8 x i8] c"release\00"
@getName = private constant [5 x i8] c"name\00"
@getUTF = private constant [11 x i8] c"UTF8String\00"
declare ptr @objc_autoreleasePoolPush()
declare void @objc_autoreleasePoolPop(ptr)
declare ptr @swift_allocObject(ptr,i64,i64)
declare ptr @swift_retain(ptr)
declare void @swift_release(ptr)
declare i64 @swift_retainCount(ptr)
declare i32 @getpid()
@probeMetadata = private constant [2 x i64] zeroinitializer
define i64 @sys(i64 %nr, i64 %a, i64 %b, i64 %c) {
  %result = call i64 asm sideeffect "svc #0x80", "={x0},{x16},{x0},{x1},{x2},~{memory},~{cc}"(i64 %nr, i64 %a, i64 %b, i64 %c)
  ret i64 %result
}
define i64 @sys6(i64 %nr,i64 %a,i64 %b,i64 %c,i64 %d,i64 %e,i64 %f) {
  %result = call i64 asm sideeffect "svc #0x80", "={x0},{x16},{x0},{x1},{x2},{x3},{x4},{x5},~{memory},~{cc}"(i64 %nr, i64 %a, i64 %b, i64 %c,i64 %d,i64 %e,i64 %f)
  ret i64 %result
}
define i32 @runtime_probe() {
  %p = call ptr @objc_autoreleasePoolPush()
  %cl = call ptr @objc_getClass(ptr @name)
  %s = call ptr @sel_registerName(ptr @sel1)
  %s2 = call ptr @sel_registerName(ptr @sel2)
  %o = call ptr @objc_msgSend(ptr %cl, ptr %s, ptr @str, ptr null)
  %n = call ptr @objc_msgSend(ptr %o, ptr %s2, ptr null, ptr null)
  %len = ptrtoint ptr %n to i64
  call void @objc_autoreleasePoolPop(ptr %p)
  %obj = call ptr @swift_allocObject(ptr @probeMetadata, i64 32, i64 7)
  %owned = call ptr @swift_retain(ptr %obj)
  %count = call i64 @swift_retainCount(ptr %obj)
  call void @swift_release(ptr %owned)
  %one = call i64 @swift_retainCount(ptr %obj)
  call void @swift_release(ptr %obj)
  %a = icmp eq i64 %len, 7
  %b = icmp eq i64 %count, 2
  %c = icmp eq i64 %one, 1
  %d = and i1 %a,%b
  %e = and i1 %c,%d
  %ok = zext i1 %e to i32
  ret i32 %ok
}
define i32 @metal_probe() {
  %p = call ptr @objc_autoreleasePoolPush()
  %cl = call ptr @objc_getClass(ptr @name)
  %s = call ptr @sel_registerName(ptr @sel1)
  %lib = call ptr @sel_registerName(ptr @libsel)
  %fn = call ptr @sel_registerName(ptr @fnsel)
  %release = call ptr @sel_registerName(ptr @releaseName)
  %getn = call ptr @sel_registerName(ptr @getName)
  %getu = call ptr @sel_registerName(ptr @getUTF)
  %file = call ptr @objc_msgSend(ptr %cl, ptr %s, ptr @libname, ptr null)
  %func = call ptr @objc_msgSend(ptr %cl, ptr %s, ptr @fnname, ptr null)
  %device = call ptr @MTLCreateSystemDefaultDevice()
  %ns = call ptr @objc_msgSend(ptr %device, ptr %getn, ptr null, ptr null)
  %text = call ptr @objc_msgSend(ptr %ns, ptr %getu, ptr null, ptr null)
  %library = call ptr @objc_msgSend(ptr %device, ptr %lib, ptr %file, ptr null)
  %function = call ptr @objc_msgSend(ptr %library, ptr %fn, ptr %func, ptr null)
  %notnull = icmp ne ptr %function,null
  %u = call ptr @objc_msgSend(ptr %function, ptr %release, ptr null, ptr null)
  %v = call ptr @objc_msgSend(ptr %library, ptr %release, ptr null, ptr null)
  %x = call ptr @objc_msgSend(ptr %device, ptr %release, ptr null, ptr null)
  call void @objc_autoreleasePoolPop(ptr %p)
  %ok = zext i1 %notnull to i32
  ret i32 %ok
}
define i32 @main(i32 %argc, ptr %argv) {
  %h = call i32 @pebble_mix(i32 12345)
  %v = icmp eq i32 %h, 1011272156
  %pid = call i32 @getpid()
  %nr = call i64 @sys(i64 20,i64 0,i64 0,i64 0)
  %pid32 = trunc i64 %nr to i32
  %p = icmp eq i32 %pid,%pid32
  %r = call i32 @runtime_probe()
  %runtime = icmp eq i32 %r,1
  %n = call i64 @sys(i64 4,i64 1,i64 ptrtoint (ptr @msg to i64),i64 14)
  %w = icmp eq i64 %n,14
  %ok1 = and i1 %p,%w
  %ok2 = and i1 %v,%runtime
  %ok = and i1 %ok1,%ok2
  %rc = select i1 %ok, i32 0,i32 1
  ret i32 %rc
}
