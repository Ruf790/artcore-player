//!HOOK OUTPUT
//!BIND HOOKED
//!DESC ArtCore adaptive sharpening
#define AMOUNT 0.6
vec4 hook() {
    vec4 e = HOOKED_texOff(vec2(0.0));
    vec3 n = HOOKED_texOff(vec2( 0.0,-1.0)).rgb, s = HOOKED_texOff(vec2( 0.0, 1.0)).rgb;
    vec3 w = HOOKED_texOff(vec2(-1.0, 0.0)).rgb, r = HOOKED_texOff(vec2( 1.0, 0.0)).rgb;
    vec3 lo = min(e.rgb, min(min(n, s), min(w, r))), hi = max(e.rgb, max(max(n, s), max(w, r)));
    // the room left before black / white: strong edges get little, soft detail gets most — no halos
    vec3 a = sqrt(clamp(min(lo, 1.0 - hi) / max(hi, vec3(1e-4)), 0.0, 1.0));
    vec3 k = -a * mix(0.125, 0.2, AMOUNT);
    vec3 c = (e.rgb + (n + s + w + r) * k) / (1.0 + 4.0 * k);
    return vec4(clamp(c, 0.0, 1.0), e.a);
}
