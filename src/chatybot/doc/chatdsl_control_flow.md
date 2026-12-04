# ChatDSL Control Flow

A short guide to branching, looping, and procedures in ChatDSL scripts.

## How a script is read

Scripts run one line at a time, top to bottom. Each line is one of three things:

| Line starts with | Treated as |
| --- | --- |
| `/` | a command, such as `/echo` or `/file` |
| a script keyword | flow control (see below) |
| anything else | prompt text sent to the model |

A script keyword only counts as flow control when the line looks like a
construct. `if you find a bug then fix it` is a prompt. `if $count > 3 then`
is code. When in doubt, reference a variable with `$` and the line is always
code.

## Conditionals

The block form opens with `if ... then` and closes with `endif`:

```
if $score >= 8 then
  /echo strong
elseif $score >= 5 then
  /echo fair
else
  /echo weak
endif
```

The one-line form puts the command after `then`:

```
if $score >= 8 then /echo strong else /echo weak
```

Rules that matter:

- `then` is required. Without it the line is prompt text.
- `elseif` (or `elif`) must open a block, so nothing may follow its `then`.
- `else` stands alone. A one-line `else <command>` is only valid inside an
  `if ... then` line.
- A condition must name a script variable, either `$name` or a bare name that
  is set. Numeric comparisons `>= <= > <` and `== !=` all work.
- Blocks nest to any depth, and each `endif` closes exactly one `if`.

## Loops

`foreach` walks an array, a numeric range, or the lines of a text variable:

```
foreach item in fruits
  /echo ${item}
endfor

foreach page in range(1:10)
  /echo page ${page}
endfor

foreach line in lines(${file_buffer})
  /echo ${line}
endfor
```

`break` leaves the innermost loop. `endfor` closes it.

## Procedures

`defproc` defines a reusable block with named parameters. Call it with
`/proc`:

```
defproc greet(name)
  /echo Hello ${name}
endproc

/proc greet name="Ada"
```

Inside a procedure, `local x = 1` remembers the previous value of `x` and
restores it on exit. `set x = 1` changes the variable for good. Use `local`
for anything temporary.

## Timing

`wait 2` pauses for two seconds. It is often enough to let a provider settle
before the next request.

## See also

- `/docs chatdsl_guide.md` for a full tour
- `/docs chatdsl_cookbook.md` for worked recipes
- `/docs CHATDSL_TECHNICAL_GUIDE.md` for the parser and classifier rules
