# coding: utf-8
"""OMML（Word 公式）-> LaTeX 的最小可用转换。

只覆盖常见结构：分式、上下标、根式、n 元运算（积分/求和/连乘）、定界符、矩阵、
极限、函数名、上划线、重音、等式阵列；其余节点按文字透传。
覆盖度是本方案的最大不确定项，因此转换结果会带 warnings，由调用方如实报告。
"""
import re

from docx.oxml.ns import qn

_GREEK = {
    'α': r'\alpha', 'β': r'\beta', 'γ': r'\gamma', 'δ': r'\delta', 'ε': r'\epsilon',
    'ζ': r'\zeta', 'η': r'\eta', 'θ': r'\theta', 'ι': r'\iota', 'κ': r'\kappa',
    'λ': r'\lambda', 'μ': r'\mu', 'ν': r'\nu', 'ξ': r'\xi', 'ο': 'o', 'π': r'\pi',
    'ρ': r'\rho', 'σ': r'\sigma', 'τ': r'\tau', 'υ': r'\upsilon', 'φ': r'\phi',
    'χ': r'\chi', 'ψ': r'\psi', 'ω': r'\omega',
    'Γ': r'\Gamma', 'Δ': r'\Delta', 'Θ': r'\Theta', 'Λ': r'\Lambda', 'Ξ': r'\Xi',
    'Π': r'\Pi', 'Σ': r'\Sigma', 'Υ': r'\Upsilon', 'Φ': r'\Phi', 'Ψ': r'\Psi',
    'Ω': r'\Omega', 'ϑ': r'\vartheta', 'ϕ': r'\varphi', 'ϵ': r'\varepsilon',
}
_OPS = {
    '∑': r'\sum', '∏': r'\prod', '∐': r'\coprod', '∫': r'\int', '∬': r'\iint',
    '∭': r'\iiint', '∮': r'\oint', '∯': r'\oiint', '∰': r'\oiiint',
    '∂': r'\partial', '∇': r'\nabla', '∞': r'\infty', '±': r'\pm', '∓': r'\mp',
    '×': r'\times', '÷': r'\div', '⋅': r'\cdot', '·': r'\cdot', '∘': r'\circ',
    '≤': r'\le', '≥': r'\ge', '≠': r'\ne', '≈': r'\approx', '≡': r'\equiv',
    '∼': r'\sim', '≃': r'\simeq', '≅': r'\cong', '∝': r'\propto',
    '→': r'\to', '←': r'\leftarrow', '↔': r'\leftrightarrow', '⇒': r'\Rightarrow',
    '⇐': r'\Leftarrow', '⇔': r'\Leftrightarrow', '↦': r'\mapsto',
    '∈': r'\in', '∉': r'\notin', '⊂': r'\subset', '⊃': r'\supset',
    '⊆': r'\subseteq', '⊇': r'\supseteq', '∪': r'\cup', '∩': r'\cap',
    '∅': r'\emptyset', '∀': r'\forall', '∃': r'\exists', '¬': r'\neg',
    '∧': r'\land', '∨': r'\lor', '⊥': r'\perp', '∥': r'\parallel',
    '∠': r'\angle', '°': r'^{\circ}', '′': r"'", '″': r"''", '‰': r'\text{‰}',
    '℃': r'^{\circ}\mathrm{C}', '…': r'\dots', '⋯': r'\cdots', '⋮': r'\vdots',
    '⋱': r'\ddots', 'ℝ': r'\mathbb{R}', 'ℕ': r'\mathbb{N}', 'ℚ': r'\mathbb{Q}',
    'ℤ': r'\mathbb{Z}', 'ℂ': r'\mathbb{C}', '√': r'\sqrt',
    '⌈': r'\lceil', '⌉': r'\rceil', '⌊': r'\lfloor', '⌋': r'\rfloor',
    '⟨': r'\langle', '⟩': r'\rangle', '‖': r'\|', '∆': r'\Delta',
    '½': r'\tfrac{1}{2}', '¼': r'\tfrac{1}{4}', '¾': r'\tfrac{3}{4}',
    'ℏ': r'\hbar', 'ℓ': r'\ell', 'ℵ': r'\aleph',
    '⁰': '^{0}', '¹': '^{1}', '²': '^{2}', '³': '^{3}', '⁴': '^{4}',
    '⁵': '^{5}', '⁶': '^{6}', '⁷': '^{7}', '⁸': '^{8}', '⁹': '^{9}',
    '⁺': '^{+} ', '⁻': '^{-}', 'ⁿ': '^{n}',
    '₀': '_{0}', '₁': '_{1}', '₂': '_{2}', '₃': '_{3}', '₄': '_{4}',
    '₅': '_{5}', '₆': '_{6}', '₇': '_{7}', '₈': '_{8}', '₉': '_{9}',
    '₊': '_{+}', '₋': '_{-}', 'ₙ': '_{n}', 'ᵢ': '_{i}', 'ⱼ': '_{j}',
    'ᵇ': '_{b}', 'ᵀ': '^{T}', 'ᵏ': '^{k}',
}
_ESC = {'%': r'\%', '#': r'\#', '&': r'\&', '_': r'\_', '$': r'\$'}
_FUNCS = {'sin', 'cos', 'tan', 'cot', 'sec', 'csc', 'arcsin', 'arccos', 'arctan',
          'sinh', 'cosh', 'tanh', 'ln', 'log', 'lg', 'exp', 'lim', 'max', 'min',
          'sup', 'inf', 'det', 'gcd', 'dim', 'ker', 'deg', 'arg', 'hom'}
_NARY_DEFAULT = '∫'
_DELIM_DEFAULT = ('(', ')')


def _text_of(el):
    parts = []
    for node in el.iter():
        if node.tag == qn('m:t') and node.text:
            parts.append(node.text)
    return ''.join(parts)


def _esc_text(s):
    out = []
    for ch in s:
        if ch in _GREEK:
            out.append(_GREEK[ch] + ' ')
        elif ch in _OPS:
            out.append(_OPS[ch] + ' ')
        elif ch in _ESC:
            out.append(_ESC[ch])
        elif ch == '\\':
            out.append(r'\backslash ')
        elif ch == '{' or ch == '}':
            out.append('\\' + ch)
        else:
            out.append(ch)
    return ''.join(out)


def _child(el, tag):
    return el.find(qn(tag))


def _children(el, tag):
    return el.findall(qn(tag))


def _opt(el, tag, conv):
    """取子元素并转换；缺失或空内容返回 ''（避免生成 ^{} / _{} 这种空脚本）。"""
    child = _child(el, tag)
    if child is None:
        return ''
    return conv(child).strip()


def _conv(el, warn):
    """把一个 OMML 元素转成 LaTeX 片段。"""
    tag = el.tag
    if tag == qn('m:r'):
        return _esc_text(_text_of(el))
    if tag == qn('m:f'):
        n = _conv(_child(el, 'm:num'), warn) if _child(el, 'm:num') is not None else ''
        d = _conv(_child(el, 'm:den'), warn) if _child(el, 'm:den') is not None else ''
        fpr = _child(el, 'm:fPr')
        ftype = None
        if fpr is not None:
            t = _child(fpr, 'm:type')
            ftype = t.get(qn('m:val')) if t is not None else None
        if ftype == 'lin':
            return '{%s}/{%s}' % (n, d)
        if ftype == 'noBar':
            return r'\binom{%s}{%s}' % (n, d)
        return r'\frac{%s}{%s}' % (n, d)
    if tag == qn('m:sSup'):
        e, s = _opt(el, 'm:e', lambda x: _conv(x, warn)), _opt(el, 'm:sup', lambda x: _conv(x, warn))
        return ('{%s}^{%s}' % (e, s)) if s else ('{%s}' % e)
    if tag == qn('m:sSub'):
        e, s = _opt(el, 'm:e', lambda x: _conv(x, warn)), _opt(el, 'm:sub', lambda x: _conv(x, warn))
        return ('{%s}_{%s}' % (e, s)) if s else ('{%s}' % e)
    if tag == qn('m:sSubSup'):
        e, sb, sp = _opt(el, 'm:e', lambda x: _conv(x, warn)), _opt(el, 'm:sub', lambda x: _conv(x, warn)), _opt(el, 'm:sup', lambda x: _conv(x, warn))
        out = '{%s}' % e
        if sb:
            out += '_{%s}' % sb
        if sp:
            out += '^{%s}' % sp
        return out
    if tag == qn('m:rad'):
        deg = _child(el, 'm:deg')
        e = _child(el, 'm:e')
        d = _conv(deg, warn) if deg is not None and _text_of(deg).strip() else ''
        body = _conv(e, warn) if e is not None else ''
        return (r'\sqrt[%s]{%s}' % (d, body)) if d else (r'\sqrt{%s}' % body)
    if tag == qn('m:nary'):
        pr = _child(el, 'm:naryPr')
        chr_ = _NARY_DEFAULT
        sub_hide = sup_hide = False
        if pr is not None:
            c = _child(pr, 'm:chr')
            if c is not None and c.get(qn('m:val')):
                chr_ = c.get(qn('m:val'))
            for name, flag in (('m:subHide', 'sub'), ('m:supHide', 'sup')):
                node = _child(pr, name)
                if node is not None and node.get(qn('m:val')) in ('1', 'on', 'true'):
                    if flag == 'sub':
                        sub_hide = True
                    else:
                        sup_hide = True
        op = _OPS.get(chr_, r'\int')
        sb = _opt(el, 'm:sub', lambda x: _conv(x, warn))
        sp = _opt(el, 'm:sup', lambda x: _conv(x, warn))
        e = _opt(el, 'm:e', lambda x: _conv(x, warn))
        s = op
        if sb and not sub_hide:
            s += '_{%s}' % sb
        if sp and not sup_hide:
            s += '^{%s}' % sp
        return (s + ' ' + e).strip()
    if tag == qn('m:d'):
        pr = _child(el, 'm:dPr')
        beg, end = _DELIM_DEFAULT
        sep = '|'
        if pr is not None:
            b = _child(pr, 'm:begChr')
            en = _child(pr, 'm:endChr')
            sp = _child(pr, 'm:sepChr')
            if b is not None and b.get(qn('m:val')) is not None:
                beg = b.get(qn('m:val'))
            if en is not None and en.get(qn('m:val')) is not None:
                end = en.get(qn('m:val'))
            if sp is not None and sp.get(qn('m:val')) is not None:
                sep = sp.get(qn('m:val'))
        inner = [_conv(c, warn) for c in _children(el, 'm:e')]
        body = (' ' + sep + ' ').join(inner) if len(inner) > 1 else (inner[0] if inner else '')
        lb = _OPS.get(beg, beg if beg else '.')
        rb = _OPS.get(end, end if end else '.')
        if beg in ('{', '}'):
            lb = r'\{'
        if end in ('{', '}'):
            rb = r'\}'
        return r'\left%s %s \right%s' % (lb, body, rb)
    if tag == qn('m:m'):
        rows = []
        for mr in _children(el, 'm:mr'):
            rows.append(' & '.join(_conv(c, warn) for c in _children(mr, 'm:e')))
        return r'\begin{matrix} %s \end{matrix}' % (' \\\\ '.join(rows))
    if tag == qn('m:eqArr'):
        rows = [_conv(c, warn) for c in _children(el, 'm:e')]
        return r'\begin{aligned} %s \end{aligned}' % (' \\\\ '.join(rows))
    if tag == qn('m:limLow'):
        return r'\underset{%s}{%s}' % (_conv(_child(el, 'm:lim'), warn), _conv(_child(el, 'm:e'), warn))
    if tag == qn('m:limUpp'):
        return r'\overset{%s}{%s}' % (_conv(_child(el, 'm:lim'), warn), _conv(_child(el, 'm:e'), warn))
    if tag == qn('m:func'):
        name = _conv(_child(el, 'm:fName'), warn).strip()
        base = name[1:] if name.startswith('\\') else name
        fn = ('\\' + base) if base in _FUNCS else (r'\operatorname{%s}' % base)
        return '%s{%s}' % (fn, _conv(_child(el, 'm:e'), warn))
    if tag == qn('m:bar'):
        pr = _child(el, 'm:barPr')
        pos = None
        if pr is not None:
            p = _child(pr, 'm:pos')
            pos = p.get(qn('m:val')) if p is not None else None
        body = _conv(_child(el, 'm:e'), warn)
        return (r'\underline{%s}' if pos == 'bot' else r'\overline{%s}') % body
    if tag == qn('m:acc'):
        pr = _child(el, 'm:accPr')
        ch = '̂'
        if pr is not None:
            c = _child(pr, 'm:chr')
            if c is not None and c.get(qn('m:val')):
                ch = c.get(qn('m:val'))
        body = _conv(_child(el, 'm:e'), warn)
        table = {'̂': r'\hat', '̃': r'\tilde', '̄': r'\bar', '̇': r'\dot',
                 '̈': r'\ddot', '⃛': r'\dddot', '̌': r'\check', '⃗': r'\vec'}
        return '%s{%s}' % (table.get(ch, r'\hat'), body)
    if tag == qn('m:groupChr'):
        return r'\underbrace{%s}' % _conv(_child(el, 'm:e'), warn)
    if tag == qn('m:box') or tag == qn('m:borderBox'):
        return _conv(_child(el, 'm:e'), warn)
    if tag in (qn('m:e'), qn('m:num'), qn('m:den'), qn('m:sub'), qn('m:sup'),
               qn('m:deg'), qn('m:lim'), qn('m:fName')):
        return ''.join(_conv(c, warn) for c in el)
    if tag in (qn('m:oMath'), qn('m:oMathPara')):
        return ''.join(_conv(c, warn) for c in el)
    if tag == qn('m:rPr') or tag.endswith('Pr'):
        return ''
    # 未知节点：透传其中的文字并记账
    txt = _text_of(el)
    if txt:
        warn.append('未处理的 OMML 节点 %s（已按文字透传）' % tag.split('}')[-1])
        return _esc_text(txt)
    return ''.join(_conv(c, warn) for c in el)


def omml_to_tex(el):
    """返回 (tex, warnings)。"""
    warn = []
    tex = _conv(el, warn)
    tex = re.sub(r'\s+', ' ', tex).strip()
    return tex, warn
