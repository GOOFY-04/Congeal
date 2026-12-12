"""Create fixed-argument Apple ARM64 objc_msgSend call sites for the hosted sky pass.
These are test calls, not a compiled WorldRenderer.swift or an AppKit window.
"""
def encode():
    declarations=[]
    ins=[]
    def lit(s):
        v='@lit'+str(len(declarations))
        declarations.append(f'{v} = private constant [{len(s)+1} x i8] c"{s}\\00"')
        return v
    def val(a):
        if isinstance(a,int):return 'i64 '+str(a)
        return 'ptr '+a
    def call(symbol,*params):
        result='%t'+str(len(ins))
        ins.append(f'  {result} = call ptr @{symbol}('+', '.join(map(val,params))+')')
        return result
    def msg(obj,sel,*a):
        token=call('sel_registerName',lit(sel))
        return call('objc_msgSend',obj,token,*a)
    def cls(n):return call('objc_getClass',lit(n))
    def ns(n):return msg(cls('NSString'),'stringWithUTF8String:',lit(n))
    def release(o):msg(o,'release')
    pool=call('objc_autoreleasePoolPush')
    device=call('MTLCreateSystemDefaultDevice')
    msg(msg(device,'name'),'UTF8String')
    lib=msg(device,'newLibraryWithFile:error:',ns('Pebble.metallib'),'null')
    vs=msg(lib,'newFunctionWithName:',ns('sky_vs'))
    fs=msg(lib,'newFunctionWithName:',ns('sky_fs'))
    desc=msg(cls('MTLRenderPipelineDescriptor'),'new')
    msg(desc,'setVertexFunction:',vs)
    msg(desc,'setFragmentFunction:',fs)
    ps=msg(device,'newRenderPipelineStateWithDescriptor:error:',desc,'null')
    queue=msg(device,'newCommandQueue')
    cb=msg(queue,'commandBuffer')
    rp=msg(cls('MTLRenderPassDescriptor'),'renderPassDescriptor')
    encoder=msg(cb,'renderCommandEncoderWithDescriptor:',rp)
    msg(encoder,'setRenderPipelineState:',ps)
    msg(encoder,'setVertexBytes:length:atIndex:','%uniform',128,1)
    msg(encoder,'setFragmentBytes:length:atIndex:','%uniform',128,1)
    msg(encoder,'drawPrimitives:vertexStart:vertexCount:',3,0,3)
    msg(encoder,'endEncoding')
    msg(cb,'commit')
    msg(cb,'waitUntilCompleted')
    status=msg(cb,'status')
    for obj in [queue,ps,desc,vs,fs,lib,device]:release(obj)
    ins.extend([f'  call void @objc_autoreleasePoolPop(ptr {pool})',
                f'  %code = ptrtoint ptr {status} to i32','  ret i32 %code'])
    return '\n'.join(declarations+['define i32 @draw_sky(ptr %uniform) {']+ins+['}',''])
