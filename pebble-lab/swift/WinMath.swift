// Narrow replacement for the Apple simd module imports used by PebbleCore.
import Foundation
func simd_dot<T>(_ a: SIMD3<T>, _ b: SIMD3<T>) -> T where T: SIMDScalar & BinaryFloatingPoint {
    let v=a*b
    return v.x+v.y+v.z
}
func simd_cross<T>(_ a: SIMD3<T>,_ b: SIMD3<T>) -> SIMD3<T> where T: SIMDScalar & BinaryFloatingPoint {
    let x=a.y*b.z-a.z*b.y
    let y=a.z*b.x-a.x*b.z
    let z=a.x*b.y-a.y*b.x
    return SIMD3<T>(x,y,z)
}
func simd_length_squared(_ a: SIMD3<Double>) -> Double { simd_dot(a,a) }
func simd_length<T>(_ a: SIMD3<T>) -> T where T: SIMDScalar & BinaryFloatingPoint { simd_dot(a,a).squareRoot() }
func simd_distance_squared(_ a: Vec3,_ b: Vec3) -> Double {simd_length_squared(a-b)}
func simd_distance(_ a: Vec3,_ b: Vec3) -> Double {simd_length(a-b)}
func simd_normalize(_ a: SIMD3<Float>) -> SIMD3<Float> {a / simd_length(a)}
public struct simd_float4x4 {
    typealias V = SIMD4<Float>
    var data:(V,V,V,V)
    init(columns: (V,V,V,V)) {data=columns}
    init(_ a:Float){ data=(V(a,0,0,0), V(0,a,0,0), V(0,0,a,0), V(0,0,0,a)) }
    subscript(i:Int) -> V {
        get{ switch i{case 0:return data.0;case 1:return data.1;case 2:return data.2;case 3:return data.3;default:preconditionFailure()} }
        set{ switch i{case 0:data.0=newValue;case 1:data.1=newValue;case 2:data.2=newValue;case 3:data.3=newValue;default:preconditionFailure()} }
    }
}
let matrix_identity_float4x4 = simd_float4x4(1)
func CFAbsoluteTimeGetCurrent() -> Double { Date().timeIntervalSinceReferenceDate }
func *(_ lhs:Mat4,_ rhs:Mat4) -> Mat4 {
    var r = Mat4(0)
    for i in 0..<4 {
        let a=lhs[0]*rhs[i].x + lhs[1]*rhs[i].y
        let b=lhs[2]*rhs[i].z + lhs[3]*rhs[i].w
        r[i]=a+b
    }
    return r
}
